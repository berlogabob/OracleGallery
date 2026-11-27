"""The machine half of NejeDraw: the FluidNC connection, G-code generation and streaming.

Shared by the drawing tool and the Oracle exhibition app; imports neither of them except
neje_oracle.shared (settings, models, stores), which moves here in a later step.
"""
