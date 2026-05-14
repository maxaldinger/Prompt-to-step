"""Prompt to STEP — generate mechanical parts from natural language via Claude + pythonOCC.

Usage:
    python generate.py "design an espresso portafilter basket that steps from 58mm to 42mm"

Outputs:
    output/part.step
    output/render.png
"""

import argparse
import os
import subprocess
import sys
from pathlib import Path

import anthropic


REASONING_SYSTEM = """You are an expert mechanical engineer with deep knowledge of CAD, manufacturing, and pythonOCC (the Python bindings for OpenCascade).

When given a natural-language description of a mechanical part, reason out loud about the geometry. Cover:
- Key dimensions (infer reasonable engineering values for anything not specified)
- Wall thickness, fillets, draft angles, transition profiles
- Hole patterns, threads, or other features
- Engineering rationale for each choice (manufacturability, function, standard practice)
- pythonOCC construction strategy (which primitives, which boolean operations, which transformations)

Be specific. Use real numbers. Think about how the part would actually be made and how it would function. Do not write code in this step — just reason."""


CODEGEN_SYSTEM = """You are an expert mechanical engineer and pythonOCC developer.

Generate pythonOCC code that constructs the requested geometry.

STRICT REQUIREMENTS:
- Use only pythonocc-core imports (OCC.Core.*, OCC.Extend.*)
- Assign the final geometry to a module-level variable named `result` (must be a TopoDS_Shape)
- Use boolean operations (BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse, BRepAlgoAPI_Common) for features like holes
- For hole patterns, generate a REPRESENTATIVE SUBSET (max 40 holes) — performance matters
- NO print statements
- NO file I/O (the harness writes STEP and renders PNG)
- NO markdown fences, NO prose, NO preamble
- Output ONLY executable Python code

Common imports you may need:
    from OCC.Core.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakeCone, BRepPrimAPI_MakeSphere, BRepPrimAPI_MakeTorus
    from OCC.Core.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse, BRepAlgoAPI_Common
    from OCC.Core.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeWire, BRepBuilderAPI_MakeFace, BRepBuilderAPI_Transform
    from OCC.Core.gp import gp_Pnt, gp_Vec, gp_Dir, gp_Ax1, gp_Ax2, gp_Ax3, gp_Trsf, gp_OX, gp_OY, gp_OZ
    from OCC.Core.BRepFilletAPI import BRepFilletAPI_MakeFillet, BRepFilletAPI_MakeChamfer
    from OCC.Core.BRepOffsetAPI import BRepOffsetAPI_ThruSections, BRepOffsetAPI_MakePipe
    from OCC.Core.TopoDS import TopoDS_Shape
    import math

The variable `result` will be exported as STEP and rendered as PNG by the calling harness."""


RUNNER_TEMPLATE = '''"""Auto-generated runner — wraps Claude geometry code with STEP export and PNG render."""

import os
os.environ["PYTHONOCC_OFFSCREEN_RENDERER"] = "1"

import sys
import traceback

os.makedirs("output", exist_ok=True)

try:
    # ----- BEGIN GENERATED CODE -----
{generated_code}
    # ----- END GENERATED CODE -----

    if "result" not in dir() or result is None:
        raise NameError("Generated code did not produce a 'result' TopoDS_Shape variable")

    # STEP export
    from OCC.Core.STEPControl import STEPControl_Writer, STEPControl_AsIs
    from OCC.Core.IFSelect import IFSelect_RetDone

    step_writer = STEPControl_Writer()
    step_writer.Transfer(result, STEPControl_AsIs)
    status = step_writer.Write("output/part.step")
    if status != IFSelect_RetDone:
        raise RuntimeError(f"STEP write failed with IFSelect status {{status}}")

    # PNG render — white background, isometric view, no triedron.
    # The offscreen renderer ignores init_display's size and most kwargs; configure it explicitly.
    from OCC.Display.SimpleGui import init_display
    display, start_display, add_menu, add_function_to_menu = init_display()
    display.SetSize(1200, 900)
    display.hide_triedron()
    display.set_bg_gradient_color([255, 255, 255], [255, 255, 255])
    display.View_Iso()
    # dump_image=False suppresses OffscreenRenderer's auto-dump (which fires before FitAll).
    display.DisplayShape(result, update=True, color="BLACK", dump_image=False)
    display.FitAll()
    display.Repaint()
    display.View.Dump("output/render.png")

    print("OK")

except Exception as e:
    print("RUNNER_ERROR", file=sys.stderr)
    traceback.print_exc()
    sys.exit(1)
'''


def strip_code_fences(code: str) -> str:
    """Defensive: if Claude wraps in markdown fences despite instructions, strip them."""
    code = code.strip()
    if code.startswith("```"):
        lines = code.split("\n")
        lines = lines[1:]  # drop opening fence
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]  # drop closing fence
        code = "\n".join(lines)
    return code.strip()


def call_reasoning(client: anthropic.Anthropic, user_prompt: str) -> str:
    """Stage 1: Claude reasons about the geometry. Streamed to terminal."""
    print("=" * 70)
    print("REASONING")
    print("=" * 70)
    parts: list[str] = []
    with client.messages.stream(
        model="claude-opus-4-7",
        max_tokens=8000,
        thinking={"type": "adaptive"},
        system=REASONING_SYSTEM,
        messages=[{"role": "user", "content": user_prompt}],
    ) as stream:
        for text in stream.text_stream:
            print(text, end="", flush=True)
            parts.append(text)
    print("\n" + "=" * 70 + "\n")
    return "".join(parts)


def call_codegen(
    client: anthropic.Anthropic,
    user_prompt: str,
    reasoning: str,
    previous_error: str | None = None,
    previous_code: str | None = None,
) -> str:
    """Stage 2: Claude writes pythonOCC code. On retry, feed back the error."""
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

    with client.messages.stream(
        model="claude-opus-4-7",
        max_tokens=16000,
        thinking={"type": "adaptive"},
        system=CODEGEN_SYSTEM,
        messages=[{"role": "user", "content": user_content}],
    ) as stream:
        final = stream.get_final_message()

    code = "".join(b.text for b in final.content if b.type == "text")
    return strip_code_fences(code)


def execute_code(code: str) -> tuple[bool, str | None]:
    """Run generated code in a subprocess. Returns (success, error_text_if_any)."""
    indented = "\n".join(
        ("    " + line) if line.strip() else line for line in code.split("\n")
    )
    runner_source = RUNNER_TEMPLATE.format(generated_code=indented)

    runner_path = Path("_runner.py")
    runner_path.write_text(runner_source, encoding="utf-8")

    try:
        proc = subprocess.run(
            [sys.executable, str(runner_path)],
            capture_output=True,
            text=True,
            timeout=240,
        )
        if proc.returncode == 0:
            return True, None
        combined = (proc.stdout + "\n" + proc.stderr).strip()
        return False, combined
    except subprocess.TimeoutExpired:
        return False, "Subprocess timed out after 240 seconds"
    finally:
        try:
            runner_path.unlink()
        except OSError:
            pass


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Prompt to STEP — natural language to mechanical CAD via Claude + pythonOCC"
    )
    parser.add_argument("prompt", help="Natural-language description of the part")
    parser.add_argument(
        "--retries",
        type=int,
        default=3,
        help="Max self-correction attempts (default 3)",
    )
    args = parser.parse_args()

    if not os.environ.get("ANTHROPIC_API_KEY"):
        print(
            "ERROR: ANTHROPIC_API_KEY is not set. "
            "Set it in your environment and try again.",
            file=sys.stderr,
        )
        return 1

    Path("output").mkdir(exist_ok=True)
    client = anthropic.Anthropic()

    reasoning = call_reasoning(client, args.prompt)

    previous_error: str | None = None
    previous_code: str | None = None

    for attempt in range(1, args.retries + 1):
        print(f"--- Code generation attempt {attempt}/{args.retries} ---")
        code = call_codegen(client, args.prompt, reasoning, previous_error, previous_code)
        Path("output/last_code.py").write_text(code, encoding="utf-8")
        print(f"Generated {len(code)} chars. Executing...")

        success, error = execute_code(code)

        if success:
            print()
            print("=" * 70)
            print(f"SUCCESS on attempt {attempt}. Geometry compiled successfully.")
            print("=" * 70)
            print("  STEP: output/part.step")
            print("  PNG : output/render.png")
            print("  Source kept at: output/last_code.py")
            return 0

        print(f"\nAttempt {attempt} failed. Error:\n{error}\n", file=sys.stderr)
        previous_error = error
        previous_code = code

    print(
        f"\nFAILED after {args.retries} attempts. Geometry did not compile.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
