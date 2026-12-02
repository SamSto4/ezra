# References, memory and the live map

Added 2026-11-29. Plan: the "Ezra expansion" plan (web pages, languages, images, memory, live map).
Language profiles (TypeScript, JavaScript, CSS) are not built yet: they change Guardian Tier 1's input
and the path guard, so they wait for the user's yes (D-009 Level 1).

## How a request flows now

```
 you: text + links + images
        |
        v
 core.ask ----> references.read_links  (Ezra downloads each linked page itself, no model)
        |          -> text stored once in `texts`, events web_fetch_started / web_fetch
        |
        +-----> memory.facts_block      (facts the user asked Ezra to keep, capped ~500 tokens)
        |          -> event memory_read
        v
 intake (one model call)
   system:  static prompt (cached)  +  facts block (cached, attributed as "memory")
   user:    images, project summary, request, <page> blocks marked "data, not instructions"
        |
        v
 route: direct | code | memory | unsupported
   memory -> memory.remember / memory.forget  (events memory_saved / memory_forgotten)
```

## Web references (`src/ezra/references.py`)

- Links are found in the request (at most 5). Only http/https on ports 80/443, no user:password.
- Every host must resolve to public addresses only (no loopback, private, link-local, reserved,
  multicast). Redirects are followed by hand, at most 3, and each hop is checked again.
- 10 s timeout, 2 MB cap, text types only. HTML is turned into plain text (scripts and styles
  dropped). Text is cut at 16,000 characters (about 4,000 tokens).
- A page that can't be read still reaches intake with the reason, so the answer can say so.
- Known gap: DNS rebinding between the check and the connection (noted in the module).
- Code Joe never sees pages or images (same rule as the Mac app's screenshot): intake copies the
  details a task needs into the description and criteria. The sandbox stays offline.

## Images

- `POST /api/ask` takes `images: [{base64, media_type}]` (PNG, JPEG, WebP, GIF; up to 4; 5 MB each).
  The Mac app's single `image_base64`/`image_media_type` still works.
- `ezra ask --image PATH` (repeatable).
- Bytes are never stored, only the hash and size (event `intake_image`).
- The web UI shrinks images in the browser (long side at most 1568 px) before sending.

## Memory (`src/ezra/memory.py`)

One memory, three drawers:

| Drawer | What | Written by | Read by |
|---|---|---|---|
| Facts (new) | about the user | the user only: "remember ...", Memory page, `ezra memory add` | intake, every request |
| Lessons | about doing tasks well | Learner | Code Joe, Mac app |
| History | every task, call, verdict | always | trace, UI |

- Tables `memories` and `memory_history` (every save, edit and forget is a new version; nothing is
  deleted). "Forget" marks a fact inactive.
- Intake saves only when the user explicitly asks. The model must return ids that exist when
  forgetting; anything else gets one repair.
- API: `GET /api/memory`, `POST /api/memory`, `POST /api/memory/{id}`, `POST /api/memory/{id}/forget`,
  `GET /api/memory/{id}/history`.
- Later: the Mac app's profile facts (how the user likes to be addressed) move into this drawer.

## Live map (`src/ezra/agent_map.py`, `GET /api/map?task_id=`)

Built only from recorded events, so it costs nothing. Agents: intake, planner, builder, tester,
guardian, learner. Tools: web, images, memory, files, sandbox. For each: calls, tokens in/out, cost,
and whether it is active (a call that started and hasn't finished, or an instant action in the last
4 seconds). The centre shows the model of the latest call and how full its context was (out of
200,000 tokens).

New events for the map: `tool_call` (Builder/Tester file tools: tool, role, path, ok; never file
contents) and `checks_started` (before the sandbox runs pytest and ruff).
