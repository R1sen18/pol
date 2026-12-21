# Security policy

## Supported versions

Only the newest commit on the branch `main` is supported. There are no
releases and no older lines that receive fixes.

## Reporting a vulnerability

Please report a vulnerability privately through GitHub: open the "Security"
tab of this repository and choose "Report a vulnerability" (GitHub private
vulnerability reporting). Do not describe the details in a public issue or
pull request.

If that button is not offered, open an issue that only asks for a private
contact, without any details of the finding.

A useful report names the commit, the steps to reproduce the problem and
what an attacker gains by it. No response time is guaranteed.

## What polscan is built for

polscan is a local tool for one person. Some properties are deliberate and
are not vulnerabilities by themselves:

- The web interface has no login. Everyone who can reach its port can read
  everything and change the review state of signals. It binds to `127.0.0.1`
  by default and Docker Compose publishes it on `127.0.0.1:8000` only.
- The database of the Compose setup uses the fixed credentials
  `polscan` / `polscan` and is published on `127.0.0.1:5432` only. Change
  them before the database is reachable by anyone else.
- polscan only reads the public Polymarket APIs. It holds no API keys and no
  wallet keys.

Reports are welcome in particular about these protections, which the tool
relies on:

- Wallet names, market titles, tags and review notes are untrusted text. A
  way to make them run script in the interface (cross-site scripting) is a
  vulnerability.
- Another web site open in the same browser must not be able to read from or
  write to the interface: requests with a foreign `Host` header are refused
  (DNS rebinding), state-changing requests with a foreign `Origin` are
  refused (cross-site request forgery), and the pages cannot be framed.
- SQL is parameterized everywhere. A way to inject SQL through the interface
  or through data from the API is a vulnerability.

## Signals are not accusations

A signal is a statistical indicator for manual review. It does not state or
imply that a wallet committed fraud or insider trading. Please keep that in
mind when you share output of the tool.
