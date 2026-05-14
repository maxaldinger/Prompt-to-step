# Prompt to STEP

Natural language → mechanical CAD. Claude reasons about the geometry, writes pythonOCC code, the server compiles a STEP file, and the browser renders an interactive 3D model.

Ships in two surfaces:

| Surface | Entry point | Use when |
| --- | --- | --- |
| **CLI** | `generate.py` | local one-shot, also produces a PNG render |
| **Web app** | `main.py` + `index.html` (FastAPI, Dockerized, Fly.io) | shareable URL, browser-native 3D viewer, STEP download |

## CLI

Requires **conda** on PATH and `ANTHROPIC_API_KEY` set. pythonocc-core has no pip wheels.

```
setup.bat
set ANTHROPIC_API_KEY=sk-ant-...
python generate.py "design an espresso portafilter basket that steps down from 58mm to 42mm"
```

Outputs: `output/part.step`, `output/render.png`, `output/last_code.py`.

## Web app (local)

Same conda env as the CLI plus the web stack:

```
conda run -n base pip install fastapi "uvicorn[standard]" anthropic python-multipart
set ANTHROPIC_API_KEY=sk-ant-...
conda run -n base uvicorn main:app --host 0.0.0.0 --port 8080
```

Open http://localhost:8080.

## Deploy to Fly.io

One-time setup:

```
fly auth login
fly launch --no-deploy --copy-config --name prompt-to-step
fly secrets set ANTHROPIC_API_KEY=sk-ant-...
```

`fly launch` will read the existing `fly.toml`. Accept its app name (`prompt-to-step`) and region (`iad`) — or change them if you prefer. Decline its offer to deploy a database; this app has no DB.

Subsequent deploys:

```
deploy.bat
```

…which just runs `fly deploy`. Watch the build with `fly logs`.

### Knobs you may want to tweak

| File | What | Default |
| --- | --- | --- |
| `fly.toml` | `memory` | `1gb` — drop to `512mb` only if you're brave; pythonocc-core is the heavy dep |
| `fly.toml` | `primary_region` | `iad` (Virginia). Closer to Anthropic's API endpoints than EU regions. |
| `fly.toml` | `auto_stop_machines` | `stop` — machines idle off after no traffic. Set to `off` to keep the URL warm 24/7. |
| `main.py` | `REASONING_MODEL` | `claude-opus-4-7` — same model both stages. Drop to `claude-sonnet-4-6` for ~3× cheaper reasoning if you care. |
| `main.py` | `CODEGEN_MODEL` | `claude-opus-4-7` |
| `main.py` | `MAX_RETRIES` | `3` self-correction attempts |
| `main.py` | `RUNNER_TIMEOUT_SEC` | `240` — kill subprocess after 4 min |

### Notes on the runtime

- Job state lives in process memory (`JOBS` dict in `main.py`). One Fly machine, one uvicorn worker, no shared cache. Restarting the machine drops in-flight jobs. Fine for a demo.
- STEP files live in `tempfile.gettempdir()/prompt-to-step/{job_id}/`. Wiped when the machine restarts.
- The browser 3D viewer uses `occt-import-js` (WebAssembly build of OpenCascade) to parse the STEP and Three.js to render. No server-side renderer — the Docker image has no display dependencies.
- There's no rate limiting. If you put this URL anywhere public, expect somebody to burn through your Anthropic credits. Add an API-key gate or a per-IP throttle (e.g. `slowapi`) before sharing widely.
