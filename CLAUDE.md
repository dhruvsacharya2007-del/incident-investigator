# Incident Investigator

An AI agent that diagnoses faults in my webhook delivery service.
Read docs/PROGRESS.md at the start of each session.

## Your job
- Setup, Docker, dependencies, Git, running tests and fixing environment errors.
- Explain any line or function I ask about, in simple words.

## Not your job
Don't write or change the logic in these unless I clearly say "write this":
- investigator/ (models, diagnose, agent loop, tools, retrieval)
- scoring and evaluation code

If a test fails there, explain the cause and give me a hint, not the fix.
I discuss design and review this code in a separate Claude chat.

## Rules
- Never commit .env or print API keys.
- Never invent test results or benchmark numbers.
- Show me the diff and wait for my OK before you commit or push.
- Keep the agent's tools read-only.
- No LangChain or new dependencies without asking me.
- Never expose the receiver's ?mode= value or receiver logs to the agent.
- At the end of a session, update docs/PROGRESS.md: done, decisions, bugs, next.
