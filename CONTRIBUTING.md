# Contributing to Context Cloud

Thank you for helping improve Context Cloud.

## What you agree to

- **License.** Code and documentation you contribute are licensed under the Apache License, Version 2.0 ([LICENSE](LICENSE)).
- **Sign-off (DCO).** Every commit must be signed off with `git commit -s`, which adds `Signed-off-by: Your Name <you@example.com>` and certifies the Developer Certificate of Origin below. A maintainer will not merge a pull request with an unsigned commit.
- **Your own work.** Write your own code and do not paste code from sources whose license does not allow it.

## What to contribute

Bug fixes, certification rule tests, CLI improvements, documentation clarifications, and format contract fixes are welcome. Keep analysis claims grounded in verifiable tests. Before opening a pull request, run the test suite.

```sh
pip install -e ".[test,mcp]"
python -m pytest -q tests
```

## What the repository does not accept

- Compiled binaries or vendored proprietary tools.
- Code that sends repository contents or telemetry to remote servers without explicit user configuration.

## Security problems

Report security issues privately as [SECURITY.md](SECURITY.md) describes, not in a public issue or pull request.

## Conduct

Everyone taking part follows the [Code of Conduct](CODE_OF_CONDUCT.md).

## Developer Certificate of Origin

```
Developer Certificate of Origin
Version 1.1

Copyright (C) 2004, 2006 The Linux Foundation and its contributors.

Everyone is permitted to copy and distribute verbatim copies of this
license document, but changing it is not allowed.


Developer's Certificate of Origin 1.1

By making a contribution to this project, I certify that:

(a) The contribution was created in whole or in part by me and I
    have the right to submit it under the open source license
    indicated in the file; or

(b) The contribution is based upon previous work that, to the best
    of my knowledge, is covered under an appropriate open source
    license and I have the right under that license to submit that
    work with modifications, whether created in whole or in part
    by me, under the same open source license (unless I am
    permitted to submit under a different license), as indicated
    in the file; or

(c) The contribution was provided directly to me by some other
    person who certified (a), (b) or (c) and I have not modified
    it.

(d) I understand and agree that this project and the contribution
    are public and that a record of the contribution (including all
    personal information I submit with it, including my sign-off) is
    maintained indefinitely and may be redistributed consistent with
    this project or the open source license(s) involved.
```
