# Welcome to the Tools Module of ReInvention.AI Platform

Tools is a standalone product made of:
1. A portfolio of Domain MCP tool servers that perform concrete “jobs-to-be-done” (JTBD), e.g.:
   - Turn an RFP into a structured sales proposal
   - Generate pre-sales journey templates/manifests
   - Generate compliant executive summaries with citations to artifacts
2. An enterprise-grade Artifact Storage + Lineage subsystem:
   - Stores tool outputs as governed artifacts (documents, manifests, code bundles, templates, structured JSON)
   - Maintains lineage: which tool/version produced it, inputs, references, policies, run IDs, approval IDs, and downstream derivations
Tools is independently marketable as:
- “Enterprise AI job automation tools (MCP tool portfolio)”
- “Governed artifact repository with lineage and compliance evidence”
- “Reusable automation assets with stable contracts and provenance”


## Repository Overview
This repository is structured to ensure efficient navigation and quick access to relevant production code. It is maintained with a focus on clarity, organization, and adherence to best practices.

### Key Features:
- **Source Code Only**: This repository is strictly for source code. Please avoid committing any artifacts.
- **Branching Strategy**: We follow a structured branching model with the following branches ([DevOps principles](https://acn-reinvention-ai.atlassian.net/wiki/spaces/RIAI/pages/51183640/DevOps+principles)):
  - `dev`: For ongoing development.
  - `release`: For preparing production-ready releases.
  - `main`: The stable branch for production.
  - Additional version-related branches may be introduced post-General Availability (GA).
- **Code Ownership**: The `CODEOWNERS` file defines the responsible individuals or teams for maintaining the repository and ensuring compliance with established rules.
- **Dynamic Application Scans**: Bruno collections are maintained in a dedicated folder to support dynamic application scanning needs.

## Development Guidelines
- Follow the [DevOps principles of the ReInvention.AI platform](DevOps principles - Reinvention_AI - Confluence).
- Keep the repository clean and organized for efficient collaboration.
- Leverage templates and actions from the following resources:
  - [Architecture Blueprints](https://github.com/Accenture-NEU/312826_architecture_blueprints)
  - [CI/CD Actions](https://github.com/Accenture-NEU/312826_ci-cd)

## Continuous Integration (CI) Pipeline
As a contributor, you are responsible for the CI pipeline. Ensure that all changes are matching the guidelines in each static branch. Inform the `neu.riai.devops` team about any newly added artifacts that require deployment pipelines into environments.

---

Thank you for contributing to the Tools Module! Your efforts help us build and maintain the essential utilities that drive the ReInvention.AI platform.
