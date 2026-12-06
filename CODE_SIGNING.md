# Code signing policy

## Current status

The maintainer submitted the SignPath Foundation application on December 4, 2026.
On December 5, the maintainer provided the decision: signing was declined for now
because the project lacks sufficient independent adoption, public references and
evidence of sustained community engagement. The Foundation welcomes a later
application after broader recognition; no numerical threshold or approval
deadline was stated. The maintainer plans to register as an individual developer.
SignPath Foundation integration is prepared, but no Foundation approval,
certificate, organization or production signing token has been obtained for
BlockHarbor. The default release mode is `none`; these builds are unsigned.
The presence of this document is not a claim that SignPath endorses the project.

After enrollment and the first verified production signature, the project will
add this attribution to its home page and release pages:

> Free code signing provided by [SignPath.io](https://signpath.io), certificate by
> [SignPath Foundation](https://signpath.org).

## Maintainers and approval

The current maintainer, committer, reviewer and proposed signing approver is
[DedTimon / dedt1mon](https://github.com/dedt1mon). External contributions require
the maintainer's review before release. The maintainer must enable MFA for GitHub
and SignPath and configure an interactive approver in SignPath; this document does
not assert those account settings have already been completed.

The CI submitter is a dedicated SignPath CI user with access only to this
project's release signing policy. The maintainer approves each signing request
after checking its source revision and GitHub-hosted build. Approval is never
delegated to the automation or replaced by an unsigned fallback.

## Artifacts and verification

The [release workflow](.github/workflows/release.yml) builds from the exact public
source revision on GitHub-hosted runners. SignPath mode accepts the `main` branch
of `dedt1mon/BlockHarbor` only. SignPath must independently enforce this repository,
branch and trusted build system in its policy.

The owned room-status bridge is independently recompiled in both PR and release
validation using a pinned JDK and a SHA-256-pinned compile-only dependency. Every
shipped class and resource must match the source build; unexpected or duplicate
JAR members fail the gate. The real JVM contract runs against the shipped JAR.
The only packaging allowance is the new root MIT license, supplied separately
with the application and included inside newly rebuilt bridge archives.

The workflow signs `BlockHarbor.exe`, verifies its returned payload and embedded
signature, packages that signed executable, and separately requests the signature
for `BlockHarbor-Setup-VERSION.exe`. The artifact configurations restrict exact
filenames, product name and product version. The complete runtime is not
recursively submitted for signing. Upstream libraries keep their original bytes
and licenses; bundled helper executables and the NSIS uninstaller are not covered
by these two signing requests.

Windows verification requires the configured publisher, a publicly trusted
embedded Authenticode signature and timestamp. Final checksums and the update
manifest are generated after signing. `BlockHarbor-signatures.json` records the
actual results. Authenticode does not guarantee SmartScreen reputation.

## Privacy and third-party components

See the [privacy policy](PRIVACY.md), [component notices](THIRD_PARTY.md) and
[Foundation enrollment guide](docs/signpath-foundation.md). The application has
network features, so it does not claim that it never contacts external services.
The Microsoft WebView2 loader and the application's network disclosures must be
included in Foundation review; acceptance is not presumed.
Any future inclusion of Steamworks runtime components also needs review against
the Foundation's component requirements. A development SDK build is not a grant
of public signing or Steamworks service access.

Official requirements: [Foundation terms](https://signpath.org/terms),
[trusted GitHub builds](https://docs.signpath.io/trusted-build-systems/github),
[project policies](https://docs.signpath.io/projects).
