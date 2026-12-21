"""Pinned VLM policy with an explicit per-plan solver model."""
import os
SOLVER_MODEL=os.environ.get("HARBOR_SOLVER_MODEL","gpt-6.1-sol")
VLM_MODEL=os.environ.get("HARBOR_VLM_MODEL","gpt-6.1-sol")
MODEL=SOLVER_MODEL
EFFORT="high"
LOCAL_URL="http://127.0.0.1:8765/v1"
TIMEOUT=7199
