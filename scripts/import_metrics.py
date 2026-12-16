"""Import a creator-dashboard metrics export (.xlsx / .csv) into the feedback library.

    python scripts/import_metrics.py 抖音作品数据.xlsx                # platform guessed from name
    python scripts/import_metrics.py data.csv --platform shipinhao --dry-run

Needs DATABASE_URL (same as the app). Prints the import report; --json for machine output.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services.feedback.export_parser import PLATFORMS, ExportFormatError  # noqa: E402
from services.feedback.metrics_import import format_report, import_metrics_export  # noqa: E402


async def _main(args: argparse.Namespace) -> int:
    path = Path(args.file)
    try:
        report = await import_metrics_export(
            path.read_bytes(), path.name, platform=args.platform, dry_run=args.dry_run
        )
    except ExportFormatError as exc:
        print(f"无法导入：{exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(format_report(report, max_items=50))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("file")
    parser.add_argument("--platform", choices=PLATFORMS)
    parser.add_argument("--dry-run", action="store_true", help="只看匹配结果，不写库")
    parser.add_argument("--json", action="store_true")
    return asyncio.run(_main(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
