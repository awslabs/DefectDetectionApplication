#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""
Run the Jest tests of the device web UI (src/frontend), each test file in a
Jest process of its own.

Usage, after `npm ci --ignore-scripts --no-audit` in src/frontend:

    python3 .github/scripts/run_device_web_ui_tests.py

The script asks Jest for its test files (`react-scripts test --listTests`),
so a new test file needs no change here. It runs `react-scripts test` once
for each file, as many files at a time as the machine has cores, less one,
and prints a file's output when the file has finished.

A file whose run fails has failed, with one exception. When every test that
failed in a file ran past its own time limit, and nothing else failed in it,
the file is run once more, alone, after all the other files have finished.
It passes if that second run passes. No file gets a third run.

The last lines sum up the test files and the tests, and name each test that
was left out and each file that was run twice. In Actions the same lines go
to the summary of the job's run, and each file that was run twice is a
warning of the job.

This is not `npm test`, which runs every file in a few worker processes, each
worker file after file. .github/workflows/device-web-ui-tests.yml says why
the files run apart, why the tests in LEFT_OUT do not run and why a file may
get a second run.

Exit status: 0 when every test file passes, 1 when a test file fails or Jest
lists no test file, 2 when Jest cannot be run.
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

FRONTEND = os.path.realpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "src", "frontend")
)
REACT_SCRIPTS = os.path.join(FRONTEND, "node_modules", ".bin", "react-scripts")
WORKFLOW = ".github/workflows/device-web-ui-tests.yml"

# The tests that do not run, each by its name as Jest prints it, without the
# names of its describe blocks. Both are fast-check properties of
# src/components/deployed-workflow/details/DeployedWorkflowDetails.exploration.test.tsx
# that fail by chance: each draws names and expects toHaveTextContent(name),
# which collapses white space in the element's text and not in the name. A
# name that begins or ends with white space, or has two white-space
# characters in a row, fails them. Take a name out of this list once its
# property holds for such names.
LEFT_OUT = (
    "renders any non-empty name as the primary identity (property, 2.3)",
    'renders a "Name" field for any non-empty name (property, 2.4)',
)

# What Jest says of a test that ran past its time limit: the limit that the
# test itself names, or Jest's own 5 s. Of a hook that ran past its limit
# Jest says "for a hook", which this does not match.
OVER_LIMIT = re.compile(r"Exceeded timeout of (\d+) ms for a test\.")
# A test's line in Jest's verbose output, with the time the test took.
TEST_TIME = re.compile(r"^\s+[✓✕] (.+) \((\d+) ms\)$", re.MULTILINE)
# The counts of Jest's results, in the order of Jest's own `Tests:` line.
COUNTS = (
    ("failed", "numFailedTests"),
    ("skipped", "numPendingTests"),
    ("todo", "numTodoTests"),
    ("passed", "numPassedTests"),
    ("total", "numTotalTests"),
)


def name_pattern():
    """
    Return the --testNamePattern that matches every test but those in LEFT_OUT.

    Jest runs a test when the pattern matches the test's full name: the names
    of its describe blocks and its own, joined by spaces. It reads the
    pattern as a JavaScript regular expression and ignores case.
    """
    names = "|".join(re.sub(r"([\\^$.*+?()\[\]{}|])", r"\\\1", name) for name in LEFT_OUT)
    return f"^(?!(.* )?({names})$)"


def jest(*arguments):
    """Return the command of package.json's `test` script, with `arguments`."""
    return [REACT_SCRIPTS, "test", "--watchAll=false", *arguments]


def processes_at_a_time():
    """Return how many files run at a time: the cores this process may use, less one."""
    if hasattr(os, "sched_getaffinity"):
        cores = len(os.sched_getaffinity(0))
    else:
        cores = os.cpu_count() or 1
    return max(cores - 1, 1)


def run_file(path, environment, results_file):
    """
    Run one test file in a Jest process of its own and return its result.

    Jest writes its report for the reader to stderr and, with --json and
    --outputFile, the same results as JSON to `results_file`. The verdict
    and the counts come from the JSON. Only the times of the tests are read
    from the report, which is the one place where Jest 27 gives them.
    """
    command = jest("--runInBand", "--verbose", "--json", f"--outputFile={results_file}")
    if LEFT_OUT:
        command.append(f"--testNamePattern={name_pattern()}")
    command += ["--runTestsByPath", path]
    started = time.monotonic()
    finished = subprocess.run(
        command,
        cwd=FRONTEND,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    seconds = time.monotonic() - started
    output = finished.stdout.decode("utf-8", "replace")
    try:
        with open(results_file, encoding="utf-8") as handle:
            results = json.load(handle)
    except (OSError, ValueError):
        # Jest ended before it wrote its results.
        results = None

    # A title that two tests of the file share has no time here.
    times = {}
    for title, milliseconds in TEST_TIME.findall(output):
        times[title] = None if title in times else int(milliseconds)
    tests = []
    for file_results in results["testResults"] if results else []:
        for test in file_results["assertionResults"]:
            messages = test.get("failureMessages") or []
            limits = [OVER_LIMIT.search(message) for message in messages]
            tests.append(
                {
                    "name": " › ".join([*test["ancestorTitles"], test["title"]]),
                    "title": test["title"],
                    "status": test["status"],
                    "time": times.get(test["title"]),
                    # The limit, when the test failed by running past it and by nothing else.
                    "limit": int(limits[0].group(1)) if messages and all(limits) else None,
                }
            )
    failed = [test for test in tests if test["status"] == "failed"]
    # A file that Jest cannot load, and code that throws outside a test, are
    # a runtime error of the file to Jest and not a failed test.
    outside_a_test = results is None or results["numRuntimeErrorTestSuites"] > 0
    counts = {word: results[key] for word, key in COUNTS} if results else {}
    if results:
        shown = [f"{counts[word]} {word}" for word, _ in COUNTS if counts[word] or word == "total"]
    else:
        shown = ["no results from Jest"]
    return {
        "path": path,
        "status": finished.returncode,
        "output": output,
        "seconds": seconds,
        "tests": tests,
        "counts": counts,
        "counted": ", ".join(shown),
        "passed": finished.returncode == 0 and not failed and not outside_a_test,
        "skipped": [test["title"] for test in tests if test["status"] == "pending"],
        "failed": failed,
        "outside_a_test": outside_a_test,
        # The tests that ran past their time limit, when nothing else failed in the file.
        "over_limit": (
            failed
            if failed and not outside_a_test and all(test["limit"] is not None for test in failed)
            else []
        ),
    }


def show(title, result, in_actions):
    """Print one run of a file under `title`. In Actions a run that passed is folded."""
    if in_actions and result["passed"]:
        print(f"::group::{title}\n{result['output']}\n::endgroup::", flush=True)
    else:
        print(f"{title}\n{result['output']}", flush=True)


def took(test):
    """Return the time of a test as words."""
    return "a time that Jest did not print" if test["time"] is None else f"{test['time']} ms"


def second_run_lines(first, second):
    """Return the lines that name a file that was run twice, its tests and their times."""
    lines = [
        f"  {first['path']}: {'passed' if second['passed'] else 'failed'} at its second run "
        f"({first['seconds']:.0f} s, then {second['seconds']:.0f} s)"
    ]
    at_second = {test["name"]: test for test in second["tests"]}
    for test in first["over_limit"]:
        again = at_second.get(test["name"])
        if again is None:
            then = "not in the results of the second run"
        elif again["status"] == "passed":
            then = f"passed in {took(again)} at the second"
        elif again["limit"] is not None:
            then = f"over its limit again at the second, after {took(again)}"
        else:
            then = f"{again['status']} at the second"
        lines.append(
            f"    {test['name']}: over its limit of {test['limit']} ms at the first run, "
            f"after {took(test)}; {then}"
        )
    return lines


def main():
    # Jest's output holds characters outside ASCII, whatever the locale is.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    in_actions = os.environ.get("GITHUB_ACTIONS") == "true"
    # With CI set, `react-scripts test` runs the tests once and does not watch.
    environment = dict(os.environ, CI="true")

    try:
        listing = subprocess.run(
            jest("--listTests"),
            cwd=FRONTEND,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
    except OSError as error:
        print(f"run_device_web_ui_tests: cannot run {REACT_SCRIPTS}: {error}", file=sys.stderr)
        print("Run `npm ci --ignore-scripts --no-audit` in src/frontend first.", file=sys.stderr)
        return 2
    if listing.returncode != 0:
        sys.stderr.write(listing.stderr.decode("utf-8", "replace"))
        print("run_device_web_ui_tests: Jest cannot list its test files", file=sys.stderr)
        return 2
    # Jest prints the absolute path of each test file, one on a line.
    paths = sorted(
        os.path.relpath(line, FRONTEND)
        for line in listing.stdout.decode("utf-8", "replace").splitlines()
        if line.strip()
    )
    if not paths:
        print("run_device_web_ui_tests: Jest lists no test file", file=sys.stderr)
        return 1

    at_a_time = processes_at_a_time()
    print(
        f"{len(paths)} test files of src/frontend, each in a Jest process of its own, "
        f"{at_a_time} at a time",
        flush=True,
    )
    started = time.monotonic()
    first_runs = []
    second_runs = {}
    with tempfile.TemporaryDirectory() as folder:
        with ThreadPoolExecutor(max_workers=at_a_time) as pool:
            running = [
                pool.submit(run_file, path, environment, os.path.join(folder, f"{number}.json"))
                for number, path in enumerate(paths)
            ]
            for future in as_completed(running):
                result = future.result()
                first_runs.append(result)
                if result["passed"]:
                    verdict = "PASS"
                elif result["over_limit"]:
                    verdict = "AGAIN"
                else:
                    verdict = "FAIL"
                title = (
                    f"[{len(first_runs)}/{len(paths)}] {verdict} {result['path']}: "
                    f"{result['counted']} ({result['seconds']:.0f} s)"
                )
                if verdict == "AGAIN":
                    title += (
                        "\nEvery test that failed in this file ran past its time limit, and "
                        "nothing else failed in it: the file is run once more after the others."
                    )
                show(title, result, in_actions)
        # The second runs: one file at a time, when no other file is running.
        again = sorted(
            (result for result in first_runs if result["over_limit"]),
            key=lambda result: result["path"],
        )
        for number, first in enumerate(again, 1):
            second = run_file(
                first["path"], environment, os.path.join(folder, f"second-{number}.json")
            )
            second_runs[first["path"]] = second
            title = (
                f"[second run {number}/{len(again)}] {'PASS' if second['passed'] else 'FAIL'} "
                f"{second['path']}: {second['counted']} ({second['seconds']:.0f} s)"
            )
            show(title, second, in_actions)
    seconds = time.monotonic() - started

    # A file's verdict and counts are those of its last run.
    results = sorted(
        (second_runs.get(first["path"], first) for first in first_runs),
        key=lambda result: result["path"],
    )
    failed_files = [result for result in results if not result["passed"]]
    total = {word: sum(result["counts"].get(word, 0) for result in results) for word, _ in COUNTS}
    skipped = [(result["path"], name) for result in results for name in result["skipped"]]
    left_out = [(path, name) for path, name in skipped if name in LEFT_OUT]
    others = [(path, name) for path, name in skipped if name not in LEFT_OUT]

    summary = [
        f"Test files: {len(results) - len(failed_files)} passed, {len(failed_files)} failed, "
        f"{len(results)} in all, each in a Jest process of its own, "
        f"{at_a_time} at a time, in {seconds:.0f} s",
        f"Tests: {total['passed']} passed, {total['failed']} failed, {total['skipped']} skipped, "
        f"{total['todo']} todo, {total['total']} in all",
        f"Left out by name by this script: {len(left_out)} of the {len(LEFT_OUT)} in LEFT_OUT",
    ]
    summary += [f"  {path}: {name}" for path, name in left_out]
    summary.append(f"Skipped by a test file itself: {len(others)}")
    summary += [f"  {path}: {name}" for path, name in others]
    summary.append(f"Run a second time, after a test ran past its time limit: {len(again)}")
    for first in again:
        summary += second_run_lines(first, second_runs[first["path"]])
    if failed_files:
        summary.append(f"Failed test files: {len(failed_files)}")
        for result in failed_files:
            summary.append(
                f"  {result['path']}: exit status {result['status']}, {result['counted']}"
                + (", at its second run" if result["path"] in second_runs else "")
            )
            summary += [f"    ● {test['name']}" for test in result["failed"]]
            if result["outside_a_test"] and result["counts"]:
                summary.append("    ● an error outside a test (Jest: Test suite failed to run)")
    summary.append(f"This is not `npm test`: {WORKFLOW} says what it does not show.")
    print("\n".join(summary), flush=True)

    if in_actions:
        # A file that was run twice is a warning of the job, so that a green
        # run shows it without its log. The message is escaped the way
        # @actions/core does (escapeData in
        # https://github.com/actions/toolkit/blob/main/packages/core/src/command.ts).
        for first in again:
            message = "\n".join(
                [
                    "A test file was run a second time, after a test ran past its time limit:",
                    *second_run_lines(first, second_runs[first["path"]]),
                ]
            )
            message = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
            print(f"::warning title=Device web UI tests::{message}", flush=True)
    # In Actions the last lines also go to the summary of the job's run.
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_file:
        with open(summary_file, "a", encoding="utf-8") as handle:
            handle.write("### Device web UI Jest tests\n\n")
            if again:
                handle.write(
                    f"**Test files that were run a second time, after a test ran past its "
                    f"time limit: {len(again)}.** The lines below name each of them.\n\n"
                )
            handle.write("```\n" + "\n".join(summary) + "\n```\n")
    return 1 if failed_files else 0


if __name__ == "__main__":
    sys.exit(main())
