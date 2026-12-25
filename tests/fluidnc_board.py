"""A FluidNC 4.1.1 board on localhost, as far as printing from its card needs one.

Real sockets on both ports, so sleep, WiFi loss and a second connection are the real thing.
What it answers was read from the 4.1.1 source, not recorded from the plotter:
- `$SD/Run` is acknowledged when the file has been read to its end, not when it starts;
- status carries `SD:<percent read>,<path>` while the job is open, and the percent runs ahead
  of the pen by the planner;
- while a job runs, other G-code gets error:120; `? ! ~` and Ctrl-X work from any connection;
- the job outlives the connection that started it;
- Ctrl-X from a completed hold goes to Idle with the position kept, while moving to Alarm;
- the upload checks the size only when it is in the address as `<file name>S`.
"""

from __future__ import annotations

import json
import re
import socket
import threading
import time
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

PLANNER = 18
TICK_SECONDS = 0.005


class FakeBoard:
    def __init__(self, *, lines_per_tick: int = 1, work_zero: tuple[float, float] = (100.0, 50.0)) -> None:
        self.lines_per_tick = lines_per_tick
        self.work_zero = work_zero
        self.state = "Idle"
        self.files: dict[str, bytes] = {}
        self.drawn: list[str] = []  # job lines the pen has finished
        self.direct: list[str] = []  # G-code sent over a connection
        self.commands: list[str] = []
        self.connections = 0
        self.wrong_answers = 0  # HTTP requests that came while the board was moving
        self.card = "Ok"  # what the upload answers
        self.lose_bytes = 0  # the card silently keeps less than it was sent
        self.fail_at: int | None = None  # job line that puts the board in Alarm
        self.motors_on = True
        self._x = self._y = 0.0
        self._job: list[str] | None = None
        self._job_name = ""
        self._job_size = 0
        self._read = 0
        self._planned: list[str] = []
        self._waiting_ok: socket.socket | None = None
        self._holding = 0
        self._conns: set[socket.socket] = set()
        self._lock = threading.RLock()
        self._closing = False
        self._listen()
        board = self

        class Http(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                board._upload(self)

            def do_GET(self) -> None:
                self.send_response(200)
                self.end_headers()

            def log_message(self, *_args: object) -> None:
                pass

        self._http = ThreadingHTTPServer(("127.0.0.1", 0), Http)
        self.http_url = f"http://127.0.0.1:{self._http.server_port}"
        threading.Thread(target=self._http.serve_forever, daemon=True).start()
        threading.Thread(target=self._run, daemon=True).start()

    # ---- what a test does to it -------------------------------------------------

    def drop_connections(self) -> None:
        with self._lock:
            conns, self._conns = list(self._conns), set()
        for conn in conns:
            conn.close()

    def wifi_off(self) -> None:
        self._server.close()
        self.drop_connections()

    def wifi_on(self) -> None:
        self._listen(self.port)

    def power_cycle(self) -> None:
        with self._lock:
            self._job, self._planned, self.state = None, [], "Alarm"
            self._x = self._y = 0.0
        self.drop_connections()

    def run_file(self, name: str) -> None:
        with self._lock:
            self._start(name, None)

    def close(self) -> None:
        self._closing = True
        self._http.shutdown()
        self._http.server_close()
        self.wifi_off()

    # ---- the machine ------------------------------------------------------------

    def _run(self) -> None:
        while not self._closing:
            time.sleep(TICK_SECONDS)
            with self._lock:
                if self.state == "Hold:1":
                    self._holding -= 1
                    if self._holding <= 0:
                        self.state = "Hold:0"
                if self.state != "Run":
                    continue
                for _ in range(self.lines_per_tick):
                    self._step()

    def _step(self) -> None:
        while self._job is not None and len(self._planned) < PLANNER:
            if self._read == len(self._job):
                self._job = None
                self._answer(self._waiting_ok, "ok")
                break
            if self.fail_at == self._read:
                self._abort("Alarm")
                self._say("[MSG:ERR: 33 (Invalid gcode) in /sd/nejedraw.gcode at line 7]")
                return
            self._planned.append(self._job[self._read])
            self._read += 1
        if self._planned:
            line = self._planned.pop(0)
            self.drawn.append(line)
            self._move(line)
        elif self._job is None:
            self.state = "Idle"

    def _move(self, line: str) -> None:
        for axis, value in re.findall(r"([XY])(-?[\d.]+)", line):
            if axis == "X":
                self._x = float(value) + self.work_zero[0]
            else:
                self._y = float(value) + self.work_zero[1]

    def _abort(self, state: str) -> None:
        self._job, self._planned, self.state = None, [], state

    def _start(self, name: str, asked_by: socket.socket | None) -> str | None:
        if self.state == "Alarm":
            return "Alarm\r\nerror:8"
        if name.lower() not in self.files:
            return "error:66"
        content = self.files[name.lower()]
        self._job = content.decode().splitlines()
        self._job_name, self._job_size, self._read, self._planned = name, len(content), 0, []
        self._waiting_ok, self.state = asked_by, "Run"
        return None

    # ---- telnet -----------------------------------------------------------------

    def _listen(self, port: int = 0) -> None:
        self._server = socket.create_server(("127.0.0.1", port))
        self.port = self._server.getsockname()[1]
        threading.Thread(target=self._accept, args=(self._server,), daemon=True).start()

    def _accept(self, server: socket.socket) -> None:
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            with self._lock:
                self._conns.add(conn)
                self.connections += 1
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        line = b""
        while True:
            try:
                data = conn.recv(1024)
            except OSError:
                return
            if not data:
                return
            for byte in data:
                char = bytes([byte])
                with self._lock:
                    if char in b"?!~\x18":
                        self._realtime(conn, char)
                    elif char == b"\n":
                        self._answer(conn, self._command(conn, line.decode().strip()))
                        line = b""
                    else:
                        line += char

    def _realtime(self, conn: socket.socket, char: bytes) -> None:
        if char == b"?":
            job = ""
            if self._job is not None:
                read = sum(len(line) + 1 for line in self._job[: self._read])
                job = f"|SD:{100.0 * read / self._job_size:.2f},/sd/{self._job_name}"
            self._answer(conn, f"<{self.state}|MPos:{self._x:.3f},{self._y:.3f},0.000|FS:0,0{job}>")
        elif char == b"!" and self.state in ("Run", "Idle"):
            self.state, self._holding = "Hold:1", 3
        elif char == b"~" and self.state == "Hold:0":
            self.state = "Run"
        elif char == b"\x18":
            self._abort("Idle" if self.state in ("Hold:0", "Idle") else "Alarm")
            self.motors_on = False
            self._say("Grbl 4.1 [FluidNC v4.1.1 (wifi) '$' for help]")

    def _command(self, conn: socket.socket, line: str) -> str | None:
        if not line:
            return None
        self.commands.append(line)
        if line == "$SD/List":
            return "\r\n".join([f"[FILE: {name}|SIZE:{len(data)}]" for name, data in self.files.items()] + ["ok"])
        if line == "$#":
            return f"[G54:{self.work_zero[0]:.3f},{self.work_zero[1]:.3f},0.000]\r\nok"
        if line == "$G":
            return "[GC:G0 G54 G17 G21 G90 G94 M5 M9 T0 F0 S0]\r\nok"
        if self._job is not None:
            return "error:120"
        if line == "$ME":
            self.motors_on = True
            return "ok"
        if line.startswith("$SD/Run="):
            return self._start(line.partition("=")[2].lstrip("/"), conn)
        if self.state == "Alarm":
            return "error:9"
        self.direct.append(line)
        self._move(line)
        return "ok"

    def _answer(self, conn: socket.socket | None, text: str | None) -> None:
        if conn is not None and text is not None:
            try:
                conn.sendall(text.encode() + b"\r\n")
            except OSError:
                self._conns.discard(conn)

    def _say(self, text: str) -> None:
        for conn in list(self._conns):
            self._answer(conn, text)

    # ---- the card, over HTTP ----------------------------------------------------

    def _upload(self, request: BaseHTTPRequestHandler) -> None:
        body = request.rfile.read(int(request.headers["Content-Length"]))
        with self._lock:
            if self.state != "Idle":
                self.wrong_answers += 1
                request.send_error(503, "Try again when not moving")
                return
            head = f"Content-Type: {request.headers['Content-Type']}\r\n\r\n".encode()
            part = BytesParser().parsebytes(head + body).get_payload()[0]
            name, content = str(part.get_filename()), part.get_payload(decode=True)
            content = content[: len(content) - self.lose_bytes]
            query = parse_qs(urlparse(request.path).query)
            assert int(query[f"{name}S"][0]) >= len(content)
            if self.card == "Ok":
                self.files[name.lower()] = content
        answer = json.dumps({"status": self.card}).encode()
        request.send_response(200)
        request.send_header("Content-Length", str(len(answer)))
        request.end_headers()
        request.wfile.write(answer)
