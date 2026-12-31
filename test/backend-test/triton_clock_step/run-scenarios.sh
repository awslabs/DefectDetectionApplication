#!/bin/bash
# Copyright 2026 Amazon Web Services, Inc.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# run-scenarios.sh <image> <fixed|unfixed|reload> [output directory]
#
# Runs the scenarios of README.md against the LocalServer backend image
# <image>, one after the other, and compares each with what an image with the
# fix (fixed) or without it (unfixed) shows. The harness's output of each
# scenario goes to <output directory>/<scenario>.txt (default: a new
# directory under /tmp).
#
# `reload` runs five other scenarios against an image with the fix: the stub
# is ended, and the LocalServer backend loads the model again by itself. Two
# run the model `slow`, and three the ensemble `model-a`, with the stub of one
# of its two steps ended. In the last of them the stub is killed four times
# in one process: the backend loads the model again three times and then
# stops, as it does for a fourth time within an hour. The backend is the
# image's own, or the source tree that BACKEND_SRC names.
#
# Exit status: 0 when every scenario shows what is expected of that kind of
# image. With `unfixed` that means that the fault is reproduced. 1 otherwise.
#
# An image without the fix does not show the fault in one way: after the report
# the two processes work on memory that the other has released, and the
# process ends with a signal, or hangs with the stub process busy, or keeps
# failing its runs. Each of these counts as the fault. A scenario that hangs is
# ended after LIMIT_S seconds (default 150) and reads `exit docker-137`.
#
# STRETCH=<n>, a whole number from 1 on, is for an image that runs slower than
# an image of the host's own architecture: an x86 image on an arm64 host,
# through qemu. It multiplies five numbers of `fixed` and `reload` by n and
# changes nothing of what a scenario has to show:
#   - the model's own time, 50 ms (the harness's SLOW_MS), in the scenarios
#     that end a stub: `stall`, `kill` and the five of `reload`. The signal
#     that stops or kills the stub has to arrive while the run is in flight,
#     and the shell that sends it starts slowly under emulation;
#   - the time for which a stub is stopped before it is continued, 2.5 s
#     (`stall`, `stall-reload`, `ensemble-stall-reload`);
#   - the runs of a scenario with one reload, 40, of which the last ten have
#     to complete;
#   - the distance between the four kills of `ensemble-kill-limit`, 20 runs,
#     from run 4 on; ten runs follow the fourth kill;
#   - LIMIT_S, 150, unless it is set.
# Without STRETCH, n is 1. `unfixed` is run without it: what an image without
# the fix shows in `stall` depends on when the stub continues.
set -u
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
[ $# -ge 2 ] || { echo "usage: run-scenarios.sh <image> <fixed|unfixed|reload> [output directory]" >&2; exit 64; }
image=$1
kind=$2
case "$kind" in fixed|unfixed|reload) ;; *) echo "run-scenarios.sh: fixed, unfixed or reload, not '$kind'" >&2; exit 64 ;; esac
stretch=${STRETCH:-1}
case "$stretch" in ''|0*|*[!0-9]*) echo "run-scenarios.sh: STRETCH is a whole number from 1 on, not '$stretch'" >&2; exit 64 ;; esac
[ "$kind" != unfixed ] || [ "$stretch" = 1 ] || { echo "run-scenarios.sh: STRETCH is for fixed and reload, not for unfixed" >&2; exit 64; }
out=${3:-$(mktemp -d /tmp/triton-clock-step.XXXXXX)}
mkdir -p "$out"

# What STRETCH multiplies. With 1: the model's own 50 ms, which the harness
# has without being told, a stub stopped for 2.5 s, 40 runs for one reload,
# and the kills of the limit at runs 4, 24, 44 and 64 of 74.
slow_ms=""
[ "$stretch" = 1 ] || slow_ms=" SLOW_MS=$((50 * stretch))"
hold="$((25 * stretch / 10)).$((25 * stretch % 10))"
runs=$((40 * stretch))
apart=$((20 * stretch))
kills="4,$((4 + apart)),$((4 + 2 * apart)),$((4 + 3 * apart))"
limit_runs=$((4 + 3 * apart + 10))

# name | the harness's variables
scenarios="
plain|RUNS=6 GAP_S=0.2
step-forward|RUNS=20 GAP_S=0.3 STEP_AT=5,10,15 STEP_MS=1500
step-back|RUNS=12 GAP_S=0.2 STEP_AT=4,8 STEP_MS=-1500
step-900ms|RUNS=12 GAP_S=0.2 STEP_AT=4,8 STEP_MS=900
stall|RUNS=16 GAP_S=0.45 STALL_AT=4 HOLD_S=$hold RELOAD_AT=10$slow_ms
kill|RUNS=14 GAP_S=0.45 KILL_AT=4 RELOAD_AT=9$slow_ms
freeze|RUNS=14 GAP_S=0.3 FREEZE_AT=3,6,9,12 HOLD_S=2.5
freeze-stub-first|RUNS=14 GAP_S=0.3 FREEZE_AT=3,6,9,12 HOLD_S=2.5 FREEZE_STUB_FIRST=1
"
# The scenarios of `reload`: no model is loaded again by the harness.
[ "$kind" = reload ] && scenarios="
stall-reload|RUNS=$runs GAP_S=0.5 STALL_AT=4 HOLD_S=$hold AUTO_RELOAD=1$slow_ms
kill-reload|RUNS=$runs GAP_S=0.5 KILL_AT=4 AUTO_RELOAD=1$slow_ms
ensemble-stall-reload|RUNS=$runs GAP_S=0.5 MODEL=model-a STUB_OF=base_model-a STALL_AT=4 HOLD_S=$hold AUTO_RELOAD=1$slow_ms
ensemble-kill-reload|RUNS=$runs GAP_S=0.5 MODEL=model-a STUB_OF=marshal_model-a KILL_AT=4 AUTO_RELOAD=1$slow_ms
ensemble-kill-limit|RUNS=$limit_runs GAP_S=0.5 MODEL=model-a STUB_OF=base_model-a KILL_AT=$kills AUTO_RELOAD=1$slow_ms
"

# The width of a scenario's name in its line.
width=18
[ "$kind" = reload ] && width=22

count() { grep -a -c -- "$1" "$2"; }

# expect <scenario> <file> <the harness's variables>: prints the verdict,
# returns 0 when it holds.
expect() {
    local name=$1 file=$2 vars=$3
    local completed failed status cut ended retrieve last again model step named
    local runs fourth reloads limit before after
    completed=$(count ' run [0-9]* completed in ' "$file")
    failed=$(count ' run [0-9]* FAILED after ' "$file")
    status=$(grep -a '^exit=' "$file" | tail -n 1 | cut -d= -f2)
    cut=$(count '1 wait cut short' "$file")
    ended=$(count 'It was ended when it stopped answering' "$file")
    retrieve=$(count 'Failed to retrieve the response error' "$file")
    last=$(grep -a ' done: ' "$file" | tail -n 1 | sed -n 's/.*, last failed run: \([0-9]*\);.*/\1/p')
    runs=$(sed -n 's/.*RUNS=\([0-9]*\).*/\1/p' <<< "$vars")
    model=$(sed -n 's/.*MODEL=\([^ ]*\).*/\1/p' <<< "$vars")
    step=$(sed -n 's/.*STUB_OF=\([^ ]*\).*/\1/p' <<< "$vars")
    again=$(count "Triton model ${model:-slow} is READY again .* after its stub was ended" "$file")
    # The reload's first line names the model that is loaded again and the
    # instance whose stub was ended: for an ensemble, the one of a step.
    named=$(count "Triton model ${model:-slow}: the stub process of instance ${step:-slow}_[0-9_]* was ended" "$file")
    local verdict="FAIL" note=""
    case "$kind:$name" in
        fixed:plain|unfixed:plain)
            [ "$completed" = 6 ] && [ "$failed" = 0 ] && [ "$status" = 0 ] && verdict="ok" ;;
        fixed:step-forward)
            note="three runs with a step, all complete"
            [ "$completed" = 20 ] && [ "$failed" = 0 ] && [ "$status" = 0 ] && [ "$cut" = 3 ] && verdict="ok" ;;
        unfixed:step-forward)
            note="the fault: the run with the step fails, and the process ends with a signal, hangs or keeps failing its runs"
            { [ "$failed" -gt 0 ] || [ "$status" != 0 ]; } && [ "$ended" = 0 ] && verdict="ok (fault reproduced)" ;;
        fixed:step-back|unfixed:step-back|fixed:step-900ms|unfixed:step-900ms)
            note="no fault with or without the fix"
            [ "$completed" = 12 ] && [ "$failed" = 0 ] && [ "$status" = 0 ] && verdict="ok" ;;
        fixed:stall)
            note="runs 4 to 9 fail and name the cause, runs 10 to 16 complete after the reload"
            [ "$completed" = 10 ] && [ "$failed" = 6 ] && [ "$status" = 0 ] && [ "$ended" -ge 1 ] && verdict="ok" ;;
        unfixed:stall)
            note="the fault: once the stub continues, the runs fail with 'Failed to retrieve the response error', or the process ends with a signal or hangs"
            { [ "$status" != 0 ] || [ "$retrieve" -gt 0 ]; } && [ "$ended" = 0 ] && verdict="ok (fault reproduced)" ;;
        fixed:kill)
            note="runs 4 to 8 fail and name the cause, runs 9 to 14 complete after the reload"
            [ "$completed" = 9 ] && [ "$failed" = 5 ] && [ "$status" = 0 ] && verdict="ok" ;;
        fixed:freeze|fixed:freeze-stub-first)
            note="the stub is as healthy as before: every run completes"
            [ "$completed" = 14 ] && [ "$failed" = 0 ] && [ "$status" = 0 ] && verdict="ok" ;;
        unfixed:kill|unfixed:freeze|unfixed:freeze-stub-first)
            note="recorded, not judged"
            verdict="ok (not judged)" ;;
        reload:stall-reload|reload:kill-reload|reload:ensemble-stall-reload|reload:ensemble-kill-reload)
            # The last failed run is not among the last ten: of 40 runs, it
            # is run 30 or an earlier one.
            note="the run in which the stub is ended fails, the backend loads the model again by itself, and the last ten runs complete; last failed run: ${last:-none}"
            [ "$failed" -ge 1 ] && [ "${last:-$runs}" -le $((runs - 10)) ] && [ "$status" = 0 ] && [ "$named" -ge 1 ] && [ "$again" -ge 1 ] && verdict="ok" ;;
        reload:ensemble-kill-limit)
            # The stub is killed four times in one process. The backend
            # numbers its reloads 1, 2 and 3 and brings the model back each
            # time, so the run before the fourth kill completes. At the
            # fourth it logs the limit once and loads nothing: every run
            # from there to the last one fails.
            fourth=$(sed -n 's/.*KILL_AT=[0-9,]*,\([0-9]*\).*/\1/p' <<< "$vars")
            reloads=$(grep -a -o 'automatic reload [0-9]* of at most 3 in an hour' "$file" | cut -d' ' -f3 | paste -s -d' ')
            limit=$(count 'is not loaded again by itself until one of those reloads is an hour old' "$file")
            before=$(count " run $((fourth - 1)) completed in " "$file")
            after=$(grep -a ' run [0-9]* completed in ' "$file" | sed 's/.* run \([0-9]*\) completed in .*/\1/' | awk -v n="$fourth" '$1 >= n' | wc -l)
            note="the stub is killed four times in one process: three reloads, each with its READY again, then the limit's line once, and no run completes from the fourth kill on; reloads: ${reloads:-none}; READY again: $again; the limit's line: $limit; runs completed from run $fourth on: $after; last failed run: ${last:-none}"
            [ "$reloads" = "1 2 3" ] && [ "$again" = 3 ] && [ "$named" = 3 ] && [ "$limit" = 1 ] && [ "$before" = 1 ] && [ "$after" = 0 ] && [ "${last:-0}" = "$runs" ] && [ "$status" = 0 ] && verdict="ok" ;;
    esac
    printf "%-${width}s completed %-3s failed %-3s exit %-10s %s%s\n" "$name" "$completed" "$failed" "${status:-?}" "$verdict" "${note:+  [$note]}"
    [ "$verdict" != "FAIL" ]
}

echo "image: $image; expected: $kind; output: $out${STRETCH:+; STRETCH=$stretch}"
all=0
while IFS='|' read -r name vars; do
    [ -n "$name" ] || continue
    # shellcheck disable=SC2086  # the variables are separate words
    LIMIT_S="${LIMIT_S:-$((150 * stretch))}" "$here/run-scenario.sh" "$image" "$out/$name.txt" $vars
    expect "$name" "$out/$name.txt" "$vars" || all=1
done <<< "$scenarios"
if [ $all -eq 0 ]; then
    echo "RESULT: the image shows what is expected of an image that is $kind"
else
    echo "RESULT: NOT as expected of an image that is $kind"
fi
exit $all
