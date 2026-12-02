# Security

Context Cloud indexes Python and C source code locally without executing the repository's code. It confines file reads to the workspace, keeps all analysis local unless you explicitly configure a model audit endpoint, and never modifies source files during `audit` or `formats`. If you find a way around any of these boundaries, please tell us privately.

## Reporting a problem

Please report a security problem privately rather than in a public issue.

- Through GitHub's **Report a vulnerability** button on this repository's Security tab.
- By email to **support@crystalwardenlabs.com**, with "Security" in the subject.

Say what you found, where (the file and line or command), the Context Cloud version, your Python version and operating system, and how to reproduce it. We will acknowledge a report within five working days, keep you informed while we fix it, and credit you when the fix is released unless you would rather not be named.

## How a report is handled

One person at Crystal Warden Supply Chain Labs LLC coordinates each report from the first reply to the published fix and is the reporter's single contact. A report made through **Report a vulnerability** becomes a private GitHub security advisory where the reporter and maintainers work on the fix together.

We aim to release a fix within 90 days of the report, and sooner for an issue being actively exploited. The advisory is published when the fix is released, on a date agreed with the reporter, and names the affected and fixed versions. If a fix takes longer, we say so and agree on a new date rather than letting the report go quiet.

## What is in scope

- Workspace confinement bypasses where indexing, `lsp_proxy`, `audit`, `formats`, or `serve-mcp` reads or writes files outside the configured workspace or index path.
- Code execution caused by indexing untrusted source files, reading `formats.toml`, reading `compile_commands.json`, or parsing SCIP or clang AST data.
- Unexpected network access when no model audit endpoint is configured, or the model audit client ignoring its endpoint restrictions.
- Command injection through file paths, compiler flags, or external tool invocations (`scip-python`, `clang`, `pyrefly`).

Bugs in static analysis precision or recall that do not cross a security boundary can be filed as normal public issues.
