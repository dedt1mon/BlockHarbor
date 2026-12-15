"""Compile-time failure labels for the opt-in Windows installer audit build.

Normal installers still report NSIS failure code 2. The diagnostic map changes
only explicit guard exit codes; it does not change checks, retries or cleanup.
Code 2 in an audit build remains an unclassified/engine NSIS failure.
"""

DIAGNOSTIC_EXIT_CODES = {
    40: "setup-lock",
    41: "launcher-busy",
    42: "invalid-language",
    43: "language-registry",
    44: "language-handoff",
    45: "autoupdate-target-missing",
    46: "privacy-handoff",
    47: "application-copy",
    48: "application-replace",
    49: "uninstaller-write",
    50: "install-registration",
    51: "uninstall-owner-wait",
    52: "unregistered-data-removal",
    53: "cleanup-temp",
    54: "cleanup-extract",
    55: "cleanup-start",
    56: "cleanup-failed",
    57: "application-remove",
    58: "install-target",
}

# Both ordinary and diagnostic builds receive the same symbolic map. Only the
# separate explicit diagnostic define changes BHFailureExit's emitted code.
NSIS_FAILURE_DEFINES = {
    "BH_FAILURE_" + label.replace("-", "_").upper(): code
    for code, label in DIAGNOSTIC_EXIT_CODES.items()
}
