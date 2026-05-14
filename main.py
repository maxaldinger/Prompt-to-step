"""Prompt to STEP — FastAPI web service wrapping the generate.py pipeline.

Reuses the system prompts and self-correction loop from generate.py, but:
  - exposes an HTTP API (POST /generate, GET /status/{job_id}, GET /download/...)
  - streams Claude's reasoning into an in-process dict that GET /status reads
  - writes outputs to a per-job temp dir instead of a fixed output/ folder
  - skips PNG rendering (the browser renders the STEP via occt-import-js + Three.js)
"""

import asyncio
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Optional

import anthropic
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

# Reuse the canonical system prompts + helper from the CLI version.
from generate import CODEGEN_SYSTEM, REASONING_SYSTEM, strip_code_fences

# Both stages on Opus 4.7 — reasoning quality matters more than per-call cost for
# this demo and complex geometry benefits from the stronger model end to end.
REASONING_MODEL = "claude-opus-4-7"
CODEGEN_MODEL = "claude-opus-4-7"
MAX_RETRIES = 3
# Per-subprocess wall clock. Hitting this terminates the retry loop —
# a timeout isn't something Claude can self-correct.
RUNNER_TIMEOUT_SEC = 90
# Total cap for the whole pipeline (reasoning + codegen + all execute attempts).
# Enforced lazily by /status, which the client polls every 2s.
JOB_TIMEOUT_SEC = 180
TIMEOUT_MESSAGE = (
    "Geometry execution timed out — part too complex for one-shot generation. "
    "Try simplifying the request."
)

TMP_BASE = Path(tempfile.gettempdir()) / "prompt-to-step"
TMP_BASE.mkdir(parents=True, exist_ok=True)

# In-process job registry. Single Fly machine, single uvicorn worker => safe.
# Each entry: {"status": str, "reasoning": str, "error": Optional[str]}
JOBS: dict[str, dict[str, Any]] = {}

app = FastAPI(title="Prompt to STEP")


# Same shape as generate.py's runner, minus the PNG render and parameterized on
# the job dir. Placeholder-replace (not str.format) so generated Python code
# with literal braces doesn't blow up the template.
RUNNER_TEMPLATE = '''import os
import sys
import traceback

JOB_DIR = r"__JOB_DIR__"
os.makedirs(JOB_DIR, exist_ok=True)

try:
    # ----- BEGIN GENERATED CODE -----
__GENERATED_CODE__
    # ----- END GENERATED CODE -----

    if "result" not in dir() or result is None:
        raise NameError("Generated code did not produce a 'result' TopoDS_Shape variable")

    from OCC.Core.STEPControl import STEPControl_Writer, STEPControl_AsIs
    from OCC.Core.IFSelect import IFSelect_RetDone

    step_writer = STEPControl_Writer()
    step_writer.Transfer(result, STEPControl_AsIs)
    status = step_writer.Write(os.path.join(JOB_DIR, "part.step"))
    if status != IFSelect_RetDone:
        raise RuntimeError("STEP write failed with IFSelect status %d" % status)

    print("OK")
except Exception:
    traceback.print_exc()
    sys.exit(1)
'''


def build_runner_source(job_dir: Path, code: str) -> str:
    indented = "\n".join(
        ("    " + line) if line.strip() else line for line in code.split("\n")
    )
    return RUNNER_TEMPLATE.replace("__JOB_DIR__", str(job_dir)).replace(
        "__GENERATED_CODE__", indented
    )


class GenerateRequest(BaseModel):
    prompt: str


@app.post("/generate")
async def generate(req: GenerateRequest):
    prompt = req.prompt.strip()
    if not prompt:
        raise HTTPException(400, "prompt must not be empty")
    if len(prompt) > 2000:
        raise HTTPException(400, "prompt too long (max 2000 chars)")
    job_id = uuid.uuid4().hex[:12]
    JOBS[job_id] = {
        "status": "pending",
        "reasoning": "",
        "error": None,
        "started_at": time.monotonic(),
        "task": None,
    }
    # asyncio.create_task (not BackgroundTasks) so /status can cancel a
    # runaway pipeline via task.cancel().
    JOBS[job_id]["task"] = asyncio.create_task(run_pipeline(job_id, prompt))
    return {"job_id": job_id}


@app.get("/status/{job_id}")
async def status(job_id: str):
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(404, "job not found")

    # Watchdog: kill the pipeline if it's been running too long.
    if job["status"] not in ("done", "error"):
        elapsed = time.monotonic() - job["started_at"]
        if elapsed > JOB_TIMEOUT_SEC:
            task = job.get("task")
            if task is not None and not task.done():
                task.cancel()
            job["status"] = "error"
            job["error"] = TIMEOUT_MESSAGE

    # Strip non-serializable / internal fields from the JSON response.
    return {k: v for k, v in job.items() if k not in ("task", "started_at")}


@app.get("/download/{job_id}/part.step")
async def download_step(job_id: str):
    path = TMP_BASE / job_id / "part.step"
    if not path.exists():
        raise HTTPException(404, "STEP not ready")
    return FileResponse(
        path, media_type="application/octet-stream", filename="part.step"
    )


@app.get("/download/{job_id}/part.step/raw")
async def download_step_raw(job_id: str):
    path = TMP_BASE / job_id / "part.step"
    if not path.exists():
        raise HTTPException(404, "STEP not ready")
    return FileResponse(path, media_type="application/octet-stream")


@app.get("/healthz")
async def healthz():
    return {"ok": True}


@app.get("/", response_class=HTMLResponse)
async def index():
    return Path("index.html").read_text(encoding="utf-8")


async def run_pipeline(job_id: str, user_prompt: str) -> None:
    job = JOBS[job_id]
    job_dir = TMP_BASE / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    try:
        client = anthropic.AsyncAnthropic()

        job["status"] = "reasoning"
        reasoning = await call_reasoning(client, job, user_prompt)

        previous_error: Optional[str] = None
        previous_code: Optional[str] = None

        for attempt in range(1, MAX_RETRIES + 1):
            job["status"] = "generating"
            code = await call_codegen(
                client, user_prompt, reasoning, previous_error, previous_code
            )
            (job_dir / "last_code.py").write_text(code, encoding="utf-8")

            job["status"] = "executing"
            success, err, timed_out = await execute_code(job_dir, code)
            if success:
                if job["status"] != "error":
                    job["status"] = "done"
                return
            if timed_out:
                # The generated code is genuinely too slow — Claude can't
                # self-correct a timeout. Surface immediately, skip retries.
                job["status"] = "error"
                job["error"] = TIMEOUT_MESSAGE
                return
            previous_error = err
            previous_code = code

        if job["status"] != "error":
            job["status"] = "error"
            job["error"] = (
                f"Failed after {MAX_RETRIES} attempts. Last error:\n{previous_error}"
            )
    except asyncio.CancelledError:
        # Watchdog already wrote status/error to TIMEOUT_MESSAGE — don't clobber.
        raise
    except Exception as e:
        if job["status"] != "error":
            job["status"] = "error"
            job["error"] = f"{type(e).__name__}: {e}"


async def call_reasoning(
    client: anthropic.AsyncAnthropic, job: dict[str, Any], user_prompt: str
) -> str:
    parts: list[str] = []
    async with client.messages.stream(
        model=REASONING_MODEL,
        max_tokens=8000,
        system=REASONING_SYSTEM,
        messages=[{"role": "user", "content": user_prompt}],
    ) as stream:
        async for text in stream.text_stream:
            parts.append(text)
            # Atomic string assignment — safe for concurrent reads from /status.
            job["reasoning"] = "".join(parts)
    return "".join(parts)


async def call_codegen(
    client: anthropic.AsyncAnthropic,
    user_prompt: str,
    reasoning: str,
    previous_error: Optional[str],
    previous_code: Optional[str],
) -> str:
    user_content = (
        f"Original request:\n{user_prompt}\n\n"
        f"Your engineering analysis:\n{reasoning}\n\n"
        "Now write the pythonOCC code that produces the `result` TopoDS_Shape."
    )
    if previous_error and previous_code:
        user_content += (
            f"\n\n---\n\nYour previous attempt failed with this error:\n"
            f"```\n{previous_error}\n```\n\n"
            f"Your previous code was:\n```python\n{previous_code}\n```\n\n"
            "Fix the bug. Output ONLY the corrected Python code, no markdown, no prose."
        )
    async with client.messages.stream(
        model=CODEGEN_MODEL,
        max_tokens=16000,
        thinking={"type": "adaptive"},
        system=CODEGEN_SYSTEM,
        messages=[{"role": "user", "content": user_content}],
    ) as stream:
        msg = await stream.get_final_message()
    code = "".join(b.text for b in msg.content if b.type == "text")
    return strip_code_fences(code)


def _run_subprocess_sync(args: list[str], timeout: int) -> tuple[int, str, str]:
    """Blocking subprocess.run wrapper. Called from a thread via asyncio.to_thread.

    Inputs are fully controlled (sys.executable + a path we wrote). No shell.
    Returns (returncode, stdout, stderr) — sentinel returncode=-1 means timeout.
    """
    try:
        result = subprocess.run(
            args, capture_output=True, text=True, timeout=timeout, check=False
        )
        return (result.returncode, result.stdout, result.stderr)
    except subprocess.TimeoutExpired:
        return (-1, "", f"Subprocess timed out after {timeout} seconds")


async def execute_code(
    job_dir: Path, code: str
) -> tuple[bool, Optional[str], bool]:
    """Returns (success, error_text, timed_out)."""
    runner_path = job_dir / "_runner.py"
    runner_path.write_text(build_runner_source(job_dir, code), encoding="utf-8")
    returncode, stdout, stderr = await asyncio.to_thread(
        _run_subprocess_sync,
        [sys.executable, str(runner_path)],
        RUNNER_TIMEOUT_SEC,
    )
    if returncode == 0:
        return True, None, False
    if returncode == -1:
        # _run_subprocess_sync's sentinel for subprocess.TimeoutExpired.
        return False, stderr, True
    return False, (stdout + "\n" + stderr).strip(), False
