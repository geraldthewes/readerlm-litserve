---
id: rl.test-commands
skill: practices
scope: ["**/*.py", "Makefile"]
level: mandatory
source: "AGENTS.md:8-10"
coverage_unit: review
---
Run tests with `make test` (unit + integration + elisp), unit tests only with `make test-unit`, and integration tests with `make test-integration`. `make test-integration` requires a running service.
