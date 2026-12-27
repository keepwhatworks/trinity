# Third-Party Notices

Trinity Local itself is released under the MIT License (see [`LICENSE`](LICENSE)).

This file credits the third-party components that Trinity Local bundles or
relies on. Only components that are actually present in this repository are
listed. All of them carry permissive licenses
(MIT, BSD, Apache-2.0, OFL).

---

## Fonts on the website (`docs/fonts/`)

| Component | License |
|---|---|
| Hanken Grotesk | SIL Open Font License 1.1 (`docs/fonts/HankenGrotesk-OFL.txt`) |
| JetBrains Mono | SIL Open Font License 1.1 (`docs/fonts/JetBrainsMono-OFL.txt`) |

---

## Python dependencies (installed via pip, not vendored)

Declared in [`pyproject.toml`](pyproject.toml). All are permissively licensed.

### Required

| Package | License |
|---|---|
| mcp | MIT |

### Optional (`[test]` extra)

| Package | License |
|---|---|
| pytest | MIT |

Each package's full license text ships inside its own distribution; this
table is a summary, not a substitute for those notices.

---

If you believe a component is credited incorrectly or is missing, please open
an issue at https://github.com/keepwhatworks/trinity/issues.
