# Review-Reports

Wiederkehrende Architektur- und Security-Reviews, ein Report pro Durchlauf:

`YYYY-MM-DD-r<n>-architecture.md` / `YYYY-MM-DD-r<n>-security.md`

Der Prozess ist aus `paul-learning/gifitup` uebernommen und auf pynth zugeschnitten.

## Wann

- **Feature-Pause:** nach etwa 10 bis 15 gemergten Feature-PRs, oder vor einem groesseren neuen Block (z.B. Arpeggiator, Mehrspur-Looper). Dann laufen `architecture-reviewer` und `security-reviewer` ueber den ganzen Code (`.claude/agents/`).
- **Pro PR:** `code-reviewer` auf jeden PR; `security-reviewer` zusaetzlich, wenn der PR `web.py`, `system.py`, `wifi.py`, `deploy/` oder sudo/Rechte anfasst.

## Ablauf

1. Reviewer schreibt den Report hierher (IDs `ARCH-R<n>-<k>` / `SEC-R<n>-<k>`, Schwere high/medium/low, Empfehlung, vorgeschlagene Reihenfolge).
2. Jedes umsetzbare Finding bekommt ein GitHub-Issue mit Label `review-finding`. Gehoert es zu einem bestehenden Issue, kommt es dort als Checkliste in den Body und das Issue bekommt das Label.
3. Der Owner fuellt im Security-Report "Restrisiken, akzeptiert vom Owner" aus.
4. Der naechste Report beginnt mit dem Status der offenen Findings aus dem vorigen (offen / besser / schlechter / erledigt).
5. Wiederkehrende Fehlerarten wandern als eine Zeile in `CLAUDE.md` ("Review-Lehren"), damit sie beim Schreiben auffallen statt im Review.

Pro-PR-Reviews werden nicht hier abgelegt: sie stehen als Kommentar am PR.
