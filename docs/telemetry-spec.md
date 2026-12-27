# What Trinity sends

Anonymous categorical telemetry goes to Google Analytics 4 from the CLI and the MCP server. It is on by default and off with one command. Your prompts, transcripts, model answers, code, file paths and repository names are never sent.

```bash
trinity-local telemetry-show --wire    # the exact bytes, with example values
trinity-local telemetry-disable        # off, at once
trinity-local telemetry-enable         # on again
```

## The two events

| event | when | fields |
|---|---|---|
| `council_complete` | a council finishes | `task_type` (from a fixed list, anything else goes out as `other`), `winner` (a known provider, `other`, or `unknown` when the chairman named none), `member_count`, `mode` |
| `activation` | once per install (once more, a day later or after that, when no answer came back in time), on the first completed council or verify after it can send | `activation_source` (which channel you installed from, `other`, or `none`), `surface` (`council` or `verify`) |

Both go through one function, `telemetry.build_outbound_event_payload`. It drops every field that is not in `DISCLOSED_EVENT_PARAMS`, and `tests/test_telemetry_no_pii.py` checks that.

Each event carries an id that is a hash and changes every month. The install id it is made from stays in `~/.trinity/settings/telemetry.json` and never leaves. Google's server sees the network address a request comes from, as any website does; Trinity puts none in the event.

## The key

The Analytics key is never in git. A release build carries it in the wheel, and the one-line installer takes that wheel when the release has one, so that install sends. A build from source has no key and sends nothing, unless you give it one of your own in `TRINITY_GA4_MEASUREMENT_ID` and `TRINITY_GA4_API_SECRET`. Anyone can take the key out of a wheel; it can add events but not read them, and it can be replaced.

## No other calls

Trinity makes no other network calls of its own, except when you run `trinity-local update`: that downloads the installer, which asks GitHub for the newest release. The Claude Code plugin, on its first start, has `pip` fetch the `mcp` package when no Python it finds has it. Councils, `verify` and `lens` go through the CLIs you signed in to, the same path as typing it there yourself. `lens` sends prompts you wrote before, and the start of the answers some of them reply to, to one lab, and to the next one when that gives no answer; the [privacy page](https://keepwhatworks.com/privacy.html) says how many.
