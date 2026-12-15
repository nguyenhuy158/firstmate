---
name: projects
description: Show the current Firstmate home's registered projects and their count when /projects is invoked.
user-invocable: true
metadata:
  internal: true
---

# Projects

Read `data/projects.md` from the active Firstmate home on every invocation.
From the Firstmate checkout root, run `cat "${FM_HOME:-$PWD}/data/projects.md"` so the shell resolves the active home.
Report the number of project entries and list their names in registry order, preserving spaces.
Each top-level project bullet contributes one name, ending at the first delivery-mode bracket or description separator (` - `).
An empty registry has zero projects.
If the registry is missing or unreadable, report that the list is unavailable.
