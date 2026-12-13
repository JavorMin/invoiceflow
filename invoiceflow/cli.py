"""invoiceflow CLI:  generate | ingest <folder> | eval | serve"""
import argparse
import time
from pathlib import Path

from invoiceflow import config


def main(argv=None):
    ap = argparse.ArgumentParser(prog="invoiceflow")
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("generate", help="write the synthetic labelled set (PDFs, scans, truth JSON)")
    g.add_argument("--out", default=str(config.ROOT / "data" / "labelled"))
    i = sub.add_parser("ingest", help="process every PDF/PNG/JPEG in a folder and print a summary line")
    i.add_argument("folder")
    i.add_argument("--concurrency", type=int, default=config.WORKER_CONCURRENCY)
    sub.add_parser("eval", help="accuracy script (same as python -m invoiceflow.eval)", add_help=False)
    s = sub.add_parser("serve", help="run the API + UI")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8103)
    args, rest = ap.parse_known_args(argv)
    if rest and args.cmd != "eval":
        ap.error(f"unrecognized arguments: {' '.join(rest)}")

    if args.cmd == "generate":
        from generator.generate import generate
        print(generate(Path(args.out)), "cases written to", args.out)
    elif args.cmd == "ingest":
        from invoiceflow import db, pipeline
        db.init()
        t0 = time.perf_counter()
        results = pipeline.ingest_folder(Path(args.folder), args.concurrency)
        for r in results:
            if r.get("error") or r.get("duplicate_file"):
                print(f"  {r['filename']}: {r.get('error') or r.get('message')}")
        print(f"[{config.extraction_mode()} mode] " + pipeline.summary_line(results, time.perf_counter() - t0))
    elif args.cmd == "eval":
        from invoiceflow import eval as ev
        ev.main(rest)
    elif args.cmd == "serve":
        import uvicorn
        uvicorn.run("invoiceflow.main:app", host=args.host, port=args.port)


if __name__ == "__main__":
    main()
