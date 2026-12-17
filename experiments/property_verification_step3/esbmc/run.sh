#!/bin/sh
# usage: run.sh <file> [esbmc flags...]   (inside the container; prints time, peak memory, verdict)
f=$1; shift
start=$(python3 -c 'import time; print(time.time())')
out=$(timeout 900 /esbmc/bin/esbmc "$f" "$@" 2>&1)
code=$?
secs=$(python3 -c "import time; print(round(time.time() - $start, 1))")
peak=$(python3 -c "print(round(int(open('/sys/fs/cgroup/memory.peak').read()) / 2**30, 2))" 2>/dev/null)
verdict=$(echo "$out" | grep -E "VERIFICATION (SUCCESSFUL|FAILED|UNKNOWN)" | tail -1)
[ $code = 137 ] && verdict="OUT OF MEMORY"
[ $code = 124 ] && verdict="TIMEOUT (900 s)"
[ -z "$verdict" ] && verdict="NO VERDICT (exit $code): $(echo "$out" | grep -iE "error|unsupported" | head -2 | tr '\n' ' ' | cut -c1-200)"
printf "%-34s %7ss  peak %5s GB  %s\n" "$f" "$secs" "$peak" "$verdict"
