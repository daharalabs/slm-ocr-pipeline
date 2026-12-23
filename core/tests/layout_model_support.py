"""What the tests of the layout model and its adapter share."""

import os
from pathlib import Path

# Set to 1, as CI does, to fail rather than skip when the weights are absent.
REQUIRE_LAYOUT_MODEL_VARIABLE = "SLM_OCR_REQUIRE_LAYOUT_MODEL"

# The variables by which ONNX Runtime knows a CI run, and sends nothing whatever
# else it is told.
_CI_VARIABLES = (
    "CI",
    "TF_BUILD",
    "GITHUB_ACTIONS",
    "GITLAB_CI",
    "CIRCLECI",
    "TRAVIS",
    "JENKINS_URL",
    "CODEBUILD_BUILD_ID",
    "BUILDKITE",
    "TEAMCITY_VERSION",
    "APPVEYOR",
    "BITBUCKET_BUILD_NUMBER",
    "SYSTEM_TEAMFOUNDATIONCOLLECTIONURI",
    "ORT_RUNNING_UNIT_TESTS",
)


def environment_of_a_user(home: Path) -> dict[str, str]:
    """This process's environment as a user's would be for ONNX Runtime: not a
    CI run, ``ORT_DISABLE_TELEMETRY`` not set, and ``home`` as the home
    directory."""
    environment = {
        name: value
        for name, value in os.environ.items()
        if name not in (*_CI_VARIABLES, "ORT_DISABLE_TELEMETRY")
    }
    return environment | {"HOME": str(home), "XDG_CACHE_HOME": str(home / "cache")}
