# Windows equivalent of `make verify`. Needs Docker Desktop running and uv installed. No keys needed.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
# When the output is redirected (.\verify.ps1 > verify.log, *>, 2>&1), Windows PowerShell 5.1 turns each line
# that a native program writes to stderr into an error record, and "Stop" would end this script at the first
# one: the scoreboard check prints a traceback on purpose for each injected database blip. verify.py reports
# its result in its exit code, so its stderr is only passed on here.
$ErrorActionPreference = "Continue"
uv run python scripts/verify.py @args
exit $LASTEXITCODE
