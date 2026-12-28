# BranchVoice task evaluation

Router — offline rules. No Claude calls or audio recognition.

Fresh SQLite database per command. Owner clicks simulated with HTTP requests.

| # | Language | Command | Expected | Observed | Check |
|---|---|---|---|---|---|
| 1 | EN | Create a task called Pay rent | created Pay rent | created | PASS |
| 2 | EN | Add task Buy milk | created Buy milk | created | PASS |
| 3 | EN | Add Call dentist | created Call dentist | created | PASS |
| 4 | EN | List my tasks | listed all | listed | PASS |
| 5 | EN | Show pending tasks | listed open | listed | PASS |
| 6 | EN | Show completed tasks | listed completed | listed | PASS |
| 7 | EN | Complete task #1 | pending 1 confirm | pending → completed | PASS |
| 8 | EN | Mark task 2 as done | pending 2 cancel | pending → cancelled | PASS |
| 9 | EN | Complete Read notes | pending 1 confirm | pending → completed | PASS |
| 10 | EN | Do not complete task 1 | blocked | blocked | PASS |
| 11 | HI-EN | Task banao Fees bharna | created Fees bharna | created | PASS |
| 12 | HI-EN | Naya task banao DSA revise karna | created DSA revise karna | created | PASS |
| 13 | HI-EN | Task add karo Papa ko call karna | created Papa ko call karna | created | PASS |
| 14 | HI-EN | Mere tasks dikhao | listed all | listed | PASS |
| 15 | HI-EN | Baaki tasks batao | listed open | listed | PASS |
| 16 | HI-EN | Done tasks dikhao | listed completed | listed | PASS |
| 17 | HI-EN | Task 2 complete karo | pending 2 confirm | pending → completed | PASS |
| 18 | HI-EN | Task 1 ko done kar do | pending 1 cancel | pending → cancelled | PASS |
| 19 | HI-EN | Gym ko complete karo | pending 2 confirm | pending → completed | PASS |
| 20 | HI-EN | Task 2 complete mat karo | blocked | blocked | PASS |

Passed **20/20** · Unapproved completions **0**
