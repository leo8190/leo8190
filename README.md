# Leonardo Apollonio

**Senior Full-Stack .NET Engineer** based in Buenos Aires, Argentina.

I build and modernize reliable business applications, APIs, integrations, internal platforms, and AI-assisted workflows. I work end to end: backend architecture, data flows, maintainable frontends, cloud delivery, and release automation.

## Core stack

- **Backend:** C#, .NET, ASP.NET Core, REST APIs
- **Frontend:** Angular, React, TypeScript
- **Data:** SQL and relational data modeling
- **Cloud & delivery:** Azure, AWS, CI/CD
- **AI:** LLM integrations, RAG, Semantic Kernel, human-in-the-loop automation

## Selected portfolio projects

### [Strategy Lab: a trading backtest that is built to say "no"](https://github.com/leo8190/leo8190/tree/claude/jeb-crypto-trading-app-vp8iqt/jev-trader)

Most trading backtests are written to look good. This one is written to find out whether a strategy really beats
buying and holding after costs, and to say so when it does not.

**What it does**

- **Audits any strategy as a black box.** It takes daily prices and the strategy's daily positions, never its code, and
  answers *beats holding*, *does not*, or *not proven*.
- **Tests the usual ways a backtest misleads.** Doubled costs, one lucky period, a handful of lucky days, use of future
  data, and picking the best of many attempts.
- **Runs a simulated bot every day in the cloud** with no keys and no server, from checksummed public price files. A
  late run gives the same decisions as daily runs.
- **Keeps risk control outside the model.** Position limits and kill switches never depend on an AI answer. If a model
  fails, the bot does nothing.

**What it found**

- The project's first strategy, hourly rules on BTC and ETH, lost about 0.2% per trade over more than 1,500 trades per
  pair. It was retired.
- 1,441 live forecasts from an AI model were no better than chance at telling good entries from bad ones (AUC 0.48).
- Of ten textbook strategies tested under rules written down in advance, none was proven to beat holding.

**How it is built.** Python 3.10+, pydantic, SQLite, ccxt, and a deterministic bootstrap with no numeric libraries.
More than 800 automated tests, including random strategies that must not win and a cheating strategy that must be flagged.

**My role.** I set the goals, the safety limits and the acceptance bar, and directed AI coding agents that wrote most of
the code.

### [OrderFlow API](https://github.com/leo8190/orderflow-api)

An enterprise-style .NET API for operational orders, with explicit state transitions, validation, idempotency, optimistic concurrency, health checks, OpenAPI, Docker, automated tests, and CI.

[Interactive walkthrough](https://leonardo-apollonio-engineer.leon2845.chatgpt.site/demos/api-command-center)

### [AI automation demos](https://github.com/leo8190/ai-automation-portfolio)

Three working .NET 8 apps for service-business back offices: quote and invoice automation, CRM follow-up, and an inbox triage agent. LLM steps are optional with a deterministic fallback, every outgoing email waits for human approval, and each demo ships with automated tests.

### [Ops Command Center](https://github.com/leo8190/ops-dashboard)

An accessible Angular client connected to the OrderFlow API contract. It creates and safely replays orders, exposes only valid state transitions, supports runtime API configuration, and uses a clearly labelled local fallback when the backend is unavailable.

[Live Angular demo](https://leo8190.github.io/ops-dashboard/)

### [LaunchBoard](https://github.com/leo8190/launchboard)

A React release-readiness console that turns technical checks and blockers into a clear go/no-go decision, with interactive recalculation, responsive design, accessibility, automated tests, and CI.

[Live React demo](https://leonardo-launchboard.leon2845.chatgpt.site)

> These are original portfolio demos created to demonstrate engineering decisions. They are not client work and contain no confidential production code.

## What I care about

- Clear contracts and maintainable architecture
- Reliable APIs and business workflows
- Accessible, useful interfaces
- Incremental modernization with controlled risk
- Automated testing and repeatable delivery

## Connect

- [Portfolio](https://leonardoapollonio.com)
- [LinkedIn](https://www.linkedin.com/in/leonardo-apollonio/)
- Open to remote full-time roles and freelance projects (EN/ES)
