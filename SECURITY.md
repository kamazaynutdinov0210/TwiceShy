# Security policy

## Supported version

TwiceShy is a hackathon demo. Only the current `main` branch gets security fixes.

## Report a vulnerability

Please report it privately. Do not open a public issue.

1. Open [a private report](https://github.com/kamazaynutdinov0210/TwiceShy/security/advisories/new) (you need a GitHub account).
2. Say what an attacker can do, how to repeat it, and which commit or page it affects.
3. Leave out real keys, passwords and personal data.

Two people maintain this project in their free time, so there is no guaranteed reply time and no bounty.

## What to look for

Reports on these are the most useful:

- a refund or message that is sent twice, or a refund larger than what was paid
- one visitor seeing or changing another visitor's sandbox
- customer text or model output that gets past the policy checks
- a secret that reaches a page, a log or the repository

The Break-it page causes crashes, timeouts and lost replies on purpose. Those are part of the demo.

## Testing rules

Test on your own copy: [Run it](README.md#run-it) explains how. On the live demo, please do not run load tests or
automated scanners, because all visitors share one small free server.

## What is protected, and what is not

The shop is fictional, payments are simulated by default, and Stripe works in test mode only. The
[threat model](docs/THREAT_MODEL.md) lists each protection, the test that checks it, and the known gaps.
