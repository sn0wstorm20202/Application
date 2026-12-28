
Run the full feature pipeline for: $ARGUMENTS

Execute these stages in order. Do not skip ahead. After each stage, confirm the handoff file exists before starting the next.

0. Create a new branch named feature/<short-name> from the current branch. Delete old files in .pipeline/.

1. Delegate to the planner subagent. Pass it the feature request above. Wait for .pipeline/spec.md.

2. If the spec has OPEN QUESTIONS, stop and show them to me. Otherwise, delegate to the coder subagent. Wait for .pipeline/changes.md.

3. Delegate to the tester subagent. Wait for .pipeline/test-results.md. If tests failed, stop and show me the failures.

4. Run git add -N . so new files appear in git diff, then delegate to the reviewer subagent. Show me .pipeline/review.md.

5. Report the final verdict. Commit the work to the feature branch only if the verdict is SHIP. Do not merge or push anything. Leave the branch for my review.
