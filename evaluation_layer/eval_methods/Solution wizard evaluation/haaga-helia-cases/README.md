# Haaga-Helia test cases for the Solution Wizard v2

Nine test cases (HH01–HH09) from Haaga-Helia's document "Solution Wizard test use cases and
evaluation criteria" (30 Nov 2026), with the inputs, the expected results and the judge
instructions used to score the wizard in December 2026.

## Files

| File | What it is | Shown to the wizard? |
|---|---|---|
| `cases.json` | Each case's description, the scripted answers to the wizard's questions, and the input files to upload | Yes |
| `inputs/<case>/` | The input files: PDFs, CSVs, emails, audio, a photo. All made up: the companies, people, addresses and figures do not exist | Yes |
| `expected.json` | The ground truth: 94 pass/fail checks, 9–14 per case | No |
| `judge_prompt.md` | The instructions for the judge agent that scores a session against `expected.json` | No |

## How the ground truth was made

1. The acceptance checks in Haaga-Helia's document were turned into short pass/fail lines,
   one per expected behaviour or value.
2. The input files were written to match the checks, so the right answer is known for each
   check (for example, the hotel limit for Tampere is EUR 160 per night).
3. One error has been found and fixed since: the expected totals in HH09 (16 Dec).

The checks were written by the GAIK developers. Nobody at Haaga-Helia has reviewed them yet.

## How a session is scored

1. The wizard runs the case: it gets the description, asks its questions, gets the scripted
   answers, builds the PoC and runs it on the inputs.
2. The judge agent, a separate Claude agent, reads the PoC's last test-run outputs, its code
   and the conversation, and marks each check in `expected.json` pass or fail with a
   one-line reason. It also gives a yes, partly or no for each of the ten common areas in
   Haaga-Helia's evaluation table.
3. The score is checks passed out of checks in all.

Limits: one session per case per round, so a single check can change by chance between
rounds. Three sessions per case would give a steadier score.
