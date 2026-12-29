# TwiceShy. Everything here works with no API keys and no paid services.
.PHONY: verify test run db scoreboard fault-report stripe-check record

verify:        ## tests, scoreboard, migrations, app, sample case, worker kill, image, audit, secret scan
	uv run python scripts/verify.py

test:
	uv run pytest -q

db:            ## local Postgres on 127.0.0.1:55432
	docker compose up -d

run: db        ## web + worker supervisor on http://127.0.0.1:8000
	uv run python -m twiceshy.serve --host 127.0.0.1

scoreboard:
	uv run python -m twiceshy.scoreboard --cases 36 --seed 7

fault-report:  ## new scoreboard run, then docs/FAULT_REPORT.md from it
	uv run python -m twiceshy.fault_report

stripe-check:  ## lose a refund's result against real Stripe test mode and recover it (needs your sk_test_ key)
	uv run python -m twiceshy.stripe_check

record:        ## re-record real model outputs with the free local model (needs Ollama)
	uv run python -m twiceshy.record --provider ollama --model qwen3.5:4b
