# What survives a process restart?

Run `python scripts/restart.py --samples 5` from the repository root on macOS or Linux.
The script uses standard Python, a local Unix socket and a fresh temporary
directory per sample. It requires no cluster, containers or API keys.

1. Start the same resident used by the native adapter. Apply the quick patch
   and query it again. The marker, revision counter and file hash must agree.
2. Terminate the resident and start a new process in the same directory.
   The new process recognizes the saved source by byte comparison against
   the built-in fixtures. It never executes a file supplied by the workspace.
3. Switch to baseline and regenerate the quick patch. Check the file hash
   independently after every command.

The second process can reproduce the exact source, even though its memory
marker changes and its counter resets from 2 to 1. This is why Relay checks
both memory and disk when validating a Virtax Point. A matching hash alone
would accept a cold restart.

Each duration uses the local monotonic clock through completion of the CLI
call, including its Python interpreter and any readiness retries. Cold start
and restart also include launching the resident. Termination and independent
disk validation are excluded. This control measures process behavior only.
VM restoration, container startup, network continuity and speedup require
separate measurements.
