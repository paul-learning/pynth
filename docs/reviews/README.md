# Wartbarkeits-Check

Ab und zu (etwa nach einem groesseren Feature-Block, Faustregel alle 20 bis 30 Feature-PRs) einmal
schauen, ob der Code noch wartbar ist. Bewusst schmal: pro PR gibt es nur den kurzen Selbst-Check aus `CLAUDE.md`, kein eigener
Security-Report.

## Ablauf

1. Claude mit dem Agenten `.claude/agents/architecture-reviewer.md` starten. Er schreibt einen kurzen
   Report hierher: `YYYY-MM-DD-r<n>-architecture.md`.
2. Nur Findings, die wirklich etwas bremsen, bekommen ein Issue (Label `review-finding`).
3. Der naechste Report beginnt mit dem Stand der offenen Findings aus dem vorigen.
4. Was immer wieder auffaellt, wird eine Regel in `CLAUDE.md`.

Security nur am Rand: wenn etwas offensichtlich Gefaehrliches auffaellt, kommt es als Finding mit in
den Report.
