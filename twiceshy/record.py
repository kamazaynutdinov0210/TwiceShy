"""Record real model outputs for the sample requests, for replay in the public demo.

    python -m twiceshy.record --provider ollama --model qwen3.5:4b
    python -m twiceshy.record --provider claude            (needs TWICESHY_ANTHROPIC_API_KEY)

Each sample runs through the real pipeline (Intake, Investigator with read-only tools, Reviewer,
policy) in a throwaway test sandbox. Every model call and answer is saved to recordings/<sample>.json,
failures included: a recording shows what the model really did. Nothing is invented."""
import argparse
import os
import sys
import time

from . import cases, models, pipeline, sandbox
from .config import ConfigError, load_settings
from .db import connect
from .migrate import migrate
from .recording import RecordingLLM, save_recording, write_manifest
from .samples import SAMPLES


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--provider", required=True, choices=["ollama", "openrouter", "claude"])
    ap.add_argument("--model", default=None)
    ap.add_argument("--only", nargs="*", help="sample ids (default: all)")
    ap.add_argument("--out", default=None, help="directory (default: recordings/)")
    args = ap.parse_args(argv)

    os.environ["LLM_PROVIDER"] = args.provider
    if args.model:
        os.environ["LLM_MODEL"] = args.model
    try:
        settings = load_settings()
        llm, info = models.build(settings)
    except ConfigError as e:
        print(f"cannot record: {e}", file=sys.stderr)
        return 2
    out = settings.recordings_dir if args.out is None else __import__("pathlib").Path(args.out)
    db = settings.database_url
    migrate(db)
    pset = pipeline.PipelineSettings.from_env()
    chosen = [s for s in SAMPLES if not args.only or s.id in args.only]
    done = []
    for s in chosen:
        sid = sandbox.create_sandbox(db, kind="test")
        try:
            rec = RecordingLLM(llm)
            with connect(db) as conn:
                case = cases.create_case(conn, sid, sandbox.SHOP_ID, s.message, sample_id=s.id)
            t0 = time.monotonic()
            status = pipeline.run_case(db, case["id"], rec, pset)
            path = save_recording(out, sample_id=s.id, provider=info.provider, model=info.model,
                                  calls=rec.calls, outcome=status)
            errors = sum(1 for c in rec.calls if "error" in c)
            print(f"{s.id:14} -> {status:18} {len(rec.calls)} calls, {errors} errors, "
                  f"{time.monotonic() - t0:.0f}s  {path.name}", flush=True)
            done.append(s.id)
        finally:
            sandbox.purge_sandbox(db, sid)
    existing = sorted({p.stem for p in out.glob("*.json") if p.stem != "manifest"})
    write_manifest(out, provider=info.provider, model=info.model, samples=existing)
    print(f"recorded {len(done)} sample(s) into {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
