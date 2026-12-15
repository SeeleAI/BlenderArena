"""Explicit-provider formal trials; independent of the historical launchers."""

import os

# Solver and visual judge models are deliberately separate.  The environment
# is baked into each isolated experiment image; the defaults preserve the
# existing Sol/max experiment.
MODEL = os.environ.get('HARBOR_SOLVER_MODEL', 'gpt-6.1-sol')
VLM_MODEL = os.environ.get('HARBOR_VLM_MODEL', 'gpt-6.1-sol')
EFFORT = 'high'
LOCAL_URL = 'http://127.0.0.1:8765/v1'
TIMEOUT = 7199
