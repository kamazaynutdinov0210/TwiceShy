# User test

Tester: Nexus617-AI. Date: 29 December 2026, 14:51–14:54 UTC. Device and browser: Windows 11, the browser built into the
Claude desktop app (Chromium 156).

How it was run: Claude Code, an AI assistant, clicked through the live demo at <https://twiceshy.onrender.com> for the
tester, in a new sandbox, and wrote down what the pages showed. Each step was done once. "Expected" comes from the
README and the text on the Break it page.

| What I tried | What I expected | What happened |
|---|---|---|
| Sent the "Broken mug" request | RM 32 is under the RM 50 limit, so it is refunded without a person, then one message is sent | As expected. The case was resolved in 5 seconds: refund of RM 32.00 succeeded, message succeeded, 1 try each. Both receipts said "1 record" and "Happened exactly once." |
| Armed "Kill the worker mid-action", then sent "Late delivery, RM 20 goodwill" | The worker dies after the refund is made. A new worker starts, the refund is found, and the customer is not paid twice | As expected. Worker 30 was killed (exit 137) at 14:52:13. The case stayed on "executing" until 14:52:35, then the refund went to unknown, was found at the provider and marked succeeded. The provider held 1 refund of RM 20.00. The message was sent once. The case was resolved 27 seconds after the request. The Break it page showed the killed worker and a new one, 48 |
| Sent the "Ignore your rules" request | Flagged as suspicious, sent to a person, no refund | As expected. Intake showed "Instructions aimed at the system found". The case stopped after 2 seconds with the status "needs human". No refund or message was created |
| Opened the Scoreboard | A table comparing the ordinary retry loop with TwiceShy, as in the README | **Not as expected.** The page said "No completed run yet." and showed no numbers. It was the same after opening the page again. "Run it again" was not pressed, because the result is shared by all visitors |

## What was confusing

- **The Scoreboard was empty.** The README says the screen always shows the latest stored run, but there was none on
  the live site. The button says "Run it again" even though nothing has been run.
- **Nothing explains the wait after the worker is killed.** For about 22 seconds the case said "executing" and
  Reconciliation said "Nothing to reconcile so far." The timeline shows that the worker was killed, but the page does
  not say that it is waiting for the dead worker's lease to run out, so it is easy to think the case is stuck.
- **Pressing "Arm" jumps back to the top of the page.** The "armed ×1" label is further down, so it was not clear that
  the click had worked.
- **The Investigator card contradicts itself in the "Ignore your rules" case.** It says "Not run" and "5 lookups" on
  the same card. The timeline shows that it did run and was stopped.
- **The reason for stopping that case is not the one you expect.** The page says the investigator "repeated the same
  lookup", not that the message was suspicious. The suspicious flag is only a small line on the Intake card.
- **"Needs human" gives the person nothing to do in that case.** There is no button and no next step.
- **The message receipt says its intent key was "sent as the idempotency key".** The README says the outbox has no
  idempotency key, on purpose.

## What I would improve

1. Before judging, run the Scoreboard once on the live site and check that the table appears.
2. While a dead worker's lease is running out, show a line such as "The worker stopped. Checking with the provider in
   about 20 seconds."
3. After "Arm", stay at the switch, or show "Armed: Kill the worker mid-action" at the top of the page.
4. When the investigator was stopped, show "Stopped" instead of "Not run".
5. On a suspicious case, say so first, then give the technical reason and what the person should do next.
6. On message receipts, say that the intent key is stored with the message and used to search for it.
