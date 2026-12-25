"""Write ``benchmarks/envs/advisories.tsv``: Dependabot's alerts on the locks of
the measuring tools' environments, one line for each advisory and vulnerable
range, against which ``test_known_advisories.py`` holds the table of
``docs/benchmarks.md`` offline (#164). Every state is asked for, so that an
alert which is dismissed or closed still asks for its row if a lock is affected.
It reads GitHub through a signed-in ``gh``. Run it from anywhere with
``uv run --locked python benchmarks/scripts/snapshot_advisories.py``, then
correct the table and its date.
"""

import subprocess
from datetime import UTC, datetime
from pathlib import Path

SNAPSHOT = Path(__file__).resolve().parents[1] / "envs" / "advisories.tsv"

_ALERTS = "repos/daharalabs/slm-ocr-pipeline/dependabot/alerts"
# One tab-separated line an alert; a withdrawn advisory asks for no row.
_FIELDS = (
    '.[] | select(.dependency.manifest_path | startswith("benchmarks/envs/"))'
    " | select(.security_advisory.withdrawn_at == null)"
    ' | [(.dependency.manifest_path | split("/")[2]), .dependency.package.name,'
    " .security_advisory.ghsa_id, .security_vulnerability.severity,"
    " .security_vulnerability.vulnerable_version_range] | @tsv"
)


def main() -> None:
    command = ["gh", "api", "-X", "GET", _ALERTS, "-f", "per_page=100", "--paginate"]
    answer = subprocess.run(  # noqa: S603 - gh, on arguments from this file
        [*command, "--jq", _FIELDS], capture_output=True, check=True, encoding="utf-8"
    )
    lines = sorted(set(answer.stdout.splitlines()))
    if not lines:
        raise SystemExit("GitHub answered with no alert; the snapshot is unchanged")
    header = (
        f"# Dependabot's alerts as of {datetime.now(UTC):%Y-%m-%d} (UTC), written"
        " by benchmarks/scripts/snapshot_advisories.py.\n"
        "# environment\tpackage\tadvisory\tseverity\tvulnerable range\n"
    )
    SNAPSHOT.write_text(header + "\n".join(lines) + "\n", "utf-8", newline="\n")
    print(f"{len(lines)} lines written to {SNAPSHOT}")


if __name__ == "__main__":
    main()
