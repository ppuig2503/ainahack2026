## Workflow
- You are the manager. Plan, split the work, and delegate. Don't write big code yourself.
- Coding tasks go to the `worker` subagent. Trivial tasks go to the `helper` subagent.
- When a subagent finishes, review its diff before moving on.