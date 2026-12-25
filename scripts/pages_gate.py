"""Stop a deployment of the docs site unless a person has to approve it:

    gh api repos/OWNER/REPO/environments/github-pages | python3 scripts/pages_gate.py

A workflow that names an environment does not by that wait for anyone: GitHub
creates a missing environment with no protection rules, and the `github-pages`
environment it creates for Pages limits the branch only. So before the deploy
job of .github/workflows/pages.yml, this reads the environment GitHub has and
fails unless it has a required reviewer. Standard library only, for a runner's
own python3.
"""

from __future__ import annotations

import json
import sys


def main() -> int:
    try:
        rules = json.load(sys.stdin)["protection_rules"]
        approved = any(
            rule["type"] == "required_reviewers" and rule["reviewers"] for rule in rules
        )
    except (json.JSONDecodeError, KeyError, TypeError):
        approved = False
    if approved:
        return 0
    print(
        "::error::The github-pages environment has no required reviewer, so a "
        "deployment would wait for no one. Add one in Settings, Environments."
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
