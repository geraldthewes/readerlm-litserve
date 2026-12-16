---
id: rl.deploy-flow
skill: practices
scope: ["Makefile", "Dockerfile", "requirements.txt", "deploy/*"]
level: mandatory
source: "AGENTS.md:34-38"
coverage_unit: review
---
Deployment flow: push git changes with `git push origin` (done in `make build`); build via JobForge with `jobforge submit-job --image-tags "latest" --watch --history deploy/build.yaml`; deploy to Nomad with `nomad job run deploy/readerlm-litserve.nomad`; access via the Fabio load balancer on port 9999.
