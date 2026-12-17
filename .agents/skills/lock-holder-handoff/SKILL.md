---
name: lock-holder-handoff
description: Load when the session lock is refused or the startup digest reports another live holder, and a worker or fleet action needs dispatch.
user-invocable: false
metadata:
  internal: true
---

# Lock-holder handoff

Keep the lock-refused session read-only and hand the dispatch request to the existing local holder.
The holder applies its normal intake, authority, and dispatch procedure.

1. Prepare the plain dispatch brief using the requested scope and constraints, without personal address.
2. Read the header and help of [`fm-lock-holder-handoff.sh`](../../../bin/fm-lock-holder-handoff.sh), the sole owner of resolution and delivery mechanics.
3. Preview the handoff in the operational home and inspect the single resolved target and complete message.
4. If resolution fails or is ambiguous, report the diagnostic and stop without choosing a candidate manually.
5. Send only when handoff delivery is authorized, using the script's explicit delivery option.
6. Report delivery and readback separately from dispatch completion; leave actual fleet work to the holder.

This procedure grants no lock takeover, remote-home access, or fleet mutation authority.
