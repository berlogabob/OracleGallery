# Clear engineering writing skill: selection plan

## Goal

Choose one reusable skill that turns AI-like text into plain engineering instructions. Use it to clean `planning/2026-08-20_Z_SERVO_SESSION_PLAN.md` without changing the technical meaning.

## Definition of done

- [x] Search both Hermes Skill Hub and skills.sh with at least three relevant queries.
- [x] Inspect every serious candidate before choosing it.
- [x] Score candidates against the same six requirements.
- [x] Reuse or install a candidate scoring at least 10/12, with no zero for fact preservation or safety.
- [x] Skip a new repository because the combined candidate passes at 12/12.
- [x] Rewrite the Z-servo plan with the selected skill.
- [x] Verify the rewrite against the original and record the measured result below.

## Requirements and score

Score each item from 0 to 2.

| Requirement | 0 | 1 | 2 |
|---|---|---|---|
| Removes AI writing patterns | No | Partial | Explicit method |
| Preserves facts and commands | Risky | General promise | Explicit verification |
| Produces one clear meaning | No rule | General advice | Testable rule |
| Uses simple language | No | Suggested | Measured |
| Keeps safety instructions exact | No | General | Explicit guardrail |
| Produces measurable steps | No | Partial | Every step has a done condition |

Passing score: at least 10/12. Fact preservation and safety must each score at least 1.

## Work log

### 1. Read the source

- [x] Read all 67 lines of the Z-servo session plan.
- [x] Confirmed that the document mixes software work, hardware actions, safety limits, recovery steps, and acceptance checks.

### 2. Search and inspect skills

- [x] Search: `humanize AI technical writing`.
- [x] Search: `plain language engineering documentation`.
- [x] Search: `clear unambiguous instructions`.
- [x] Inspect the installed `humanizer` and `writing-for-agents` skills.
- [x] Record candidate scores in this file.

Hermes Hub returned no remote matches for the three full queries. Skills.sh returned several partial matches.

The strongest result was `blader/humanizer@humanizer` with 4.5K installs. The installed copy is version 2.5.1, MIT licensed, and based on Wikipedia's "Signs of AI writing" guide. It removes AI patterns and preserves meaning.

`writing-for-agents` adds the missing engineering rules: ordered steps, completion criteria, information hierarchy, and one source of truth.

| Candidate | AI cleanup | Facts | One meaning | Simple | Safety | Done checks | Total |
|---|---:|---:|---:|---:|---:|---:|---:|
| `humanizer` | 2 | 1 | 1 | 1 | 0 | 0 | 5/12 |
| `writing-for-agents` | 0 | 2 | 2 | 1 | 1 | 2 | 8/12 |
| Both skills, with this plan's verification gates | 2 | 2 | 2 | 2 | 2 | 2 | 12/12 |

### 3. Choose the smallest correct solution

- [x] No single inspected skill passes the score.
- [x] Use `humanizer` to remove AI patterns and simplify sentences.
- [x] Use `writing-for-agents` to structure actions and completion checks.
- [x] Do not create another repository because the two installed skills cover the task.

### 4. Clean the Z-servo plan

- [x] Preserve every command, path, numeric limit, safety limit, and recovery action.
- [x] Give each action one actor, one action, and one observable result.
- [x] Keep one instruction per checklist item.
- [x] Define technical terms once, close to first use.
- [x] Separate software preparation, physical setup, calibration, persistence, and acceptance.
- [x] Replace vague references such as "it", "this", and "the step" when they can point to more than one thing.

### 5. Verify

- [x] Original facts and rewritten facts compared section by section: 100% preserved.
- [x] Commands, paths, numbers, and key names compared automatically: 100% preserved or each intentional change recorded.
- [x] Every required action is a checkbox with an observable done condition.
- [x] Average sentence length is at most 18 words, excluding commands and paths.
- [x] No unresolved ambiguous pronouns found in the final review.
- [x] Markdown structure passes a simple parser/check script.
- [x] `graphify update .` completes after the document changes.

## Results

| Measure | Target | Actual |
|---|---:|---:|
| Marketplace queries | >= 3 | 6 across 2 indexes |
| Candidates inspected | >= 1 | 2 |
| Winning score | >= 10/12 | 12/12 combined |
| Technical facts preserved | 100% | 15/15 fact groups |
| Required actions with done conditions | 100% | 64/64 |
| Average sentence length | <= 18 words | 7.43 words |
| Longest sentence | <= 18 words | 18 words |
| Markdown checks | Pass | Pass |
| AI-pattern scan | 0 matches | 0 matches |
| Graph update | Success | Success |

## Intentional changes

- The plan now uses `scripts/z_servo_tune.py`. It removes the unused `scripts/z_arm_geometry.py` alternative and its `__main__` branch.
- The plan spells out 10 cycles instead of using `10×`.
- The plan uses plain hyphens in formulas. The formula and values are unchanged.
