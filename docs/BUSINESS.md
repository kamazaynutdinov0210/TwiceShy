# Business notes

**TwiceShy is the execution safety layer for autonomous AI agents.** Refunds are the first use, not the whole idea.

Nothing on this page has been tested with customers. There are no users, pilots, partners or revenue. The prices are
guesses to test. What the code does today is in the [README](../README.md); this page is about who might need it.

## The problem

An agent that may refund, reship or send a message does it through a tool call. When the call's reply is lost, the
agent does not know whether the change happened. An ordinary retry then does it again, and the business pays twice.
Not retrying loses the customer's refund instead. Neither the model nor a better prompt can tell which case it is.
Only the provider's own records can.

- **Why ordinary retries are not enough.** A retry assumes that no answer means nothing happened. In the
  [scoreboard](BENCHMARK.md), a controlled experiment with injected faults, an ordinary retry loop made 21 duplicate
  refunds in 84 cases. TwiceShy made none and sent 27 cases to a person. That is a test bench, not a measurement of
  how often this happens in a real shop.
- **Why an idempotency key alone is not enough.** It works while every retry carries the same key, the provider
  remembers it, and somebody checks what happened when all tries fail. Many message, shipping and shop APIs have
  no such key at all.

## Who might buy it first

| Customer | What hurts | Why they might not buy |
|---|---|---|
| Small and medium online shops that automate customer service | Refunds and messages made twice, and nobody can say why | They may refund too rarely for it to matter |
| Platforms that sell AI agents to shops | One duplicate refund costs the trust of a merchant | They may build it themselves |
| Teams that let agents act on outside systems | No record of what the agent really did | They may keep a person in every step |

## How it helps

- One change happens once, or a person is asked. The exact promise and its limits: README,
  [What is guaranteed](../README.md#what-is-guaranteed).
- Rules about money are code that the model cannot talk its way around.
- Every step is in an append-only log, so "what happened to this refund?" has an answer.

**Beyond refunds.** The same steps (record the intent, act, ask the provider when unsure) fit store credit, reshipments,
cancellations, payouts and bookings. Each needs a provider with a way to look the change up. Only refunds and messages
are built.

## Pricing hypothesis

| Plan | For | Protected operations a month | Includes | Price to test |
|---|---|---|---|---|
| Starter | One shop trying it | 500 | One payment provider, event log, approvals | Free |
| Growth | A shop or agent platform in production | 10,000 | More integrations, audit export, alerts | US$99 a month |
| Enterprise | Platforms with many merchants | Agreed | Own deployment, single sign-on, support | Agreed |

The unit is a protected operation: one change that TwiceShy carried through to a known result. Audit export, alerts,
single sign-on and several merchants are not built.

What would prove this wrong: shops say duplicates are rare and cheap to fix by hand, or platforms say their payment
provider's idempotency keys are enough.

## Finding out

**Interview questions for a merchant**
1. Tell me about the last refund that went wrong. How did you notice?
2. How many refunds do you make in a week, and who presses the button?
3. Has a customer ever been refunded or messaged twice? What did it cost, and who cleaned up?
4. What do you do when the payment page hangs after you press "Refund"?
5. Which steps would you let software do without asking you? Up to what amount?
6. How do you check at the end of the month that refunds and orders match?
7. What do you pay today for tools that touch refunds or customer messages?

Ask about what happened, not whether they like the idea.

**Problem checklist.** The problem is worth solving for a customer if at least three hold:
- [ ] they can name a duplicate or lost refund or message from the last six months;
- [ ] it cost money or a customer, and they know roughly how much;
- [ ] software or an agent already makes refunds or sends messages for them, or will within a year;
- [ ] they have built or bought something to prevent it;
- [ ] they would let us read (not write) their refund records for a month.

**Pilot proposal**
1. *Weeks 1 and 2, read only.* Compare the shop's refunds at the provider with its own orders. Report duplicates and
   refunds nobody recorded. TwiceShy moves no money.
2. *Weeks 3 and 4, with approval.* TwiceShy makes refunds, and a person approves each one.
3. *Weeks 5 and 6, with a limit.* Refunds under an amount the merchant chooses go through on their own.

Agree beforehand on what counts as success, for example no duplicate refund and less time spent per refund. Either side
can stop after each step.

**Feedback form**
- What did you expect to happen, and what happened?
- Which case did TwiceShy send to you that it could have finished on its own?
- Which case did it finish that you would rather have seen first?
- When did you not trust what the screen said?
- Would you be disappointed if it were switched off tomorrow? Why?

## Before real merchants could use it

- Accounts, sign-in and roles. Today there is no login: a visitor's signed cookie is the only identity, and whoever holds
  it can approve.
- Several merchants in one service. Data is separated by sandbox in every query, not by database policies per merchant.
- A payment provider run live. Only Stripe test mode is allowed, on purpose, and real Stripe is unproven until
  [the check](OPERATIONS.md#stripe-test-mode-check) has been run.
- Webhooks, for refunds that fail later.
- Alerts when a case waits for a person, backups that have been restored once, and hosting that does not sleep.
- An outside security review, and advice on payment and privacy rules.
