# POC - OpenTelemetry Auto-Instrumentation (Tools Service)

**This directory contains working POC files for OpenTelemetry auto-instrumentation setup for Tools service**

> **Note:** This POC is part of a multi-service OpenTelemetry setup. For Connectors service POC files, see the [312826_Connectors repository](https://github.com/Accenture-NEU/312826_Connectors).

---

## Documentation

**For complete setup instructions, file mappings, and testing procedures, please refer to:**

📖 **[Connectors POC README](../../312826_Connectors/poc/poc_auto_instrumentation_otel/README.md)** (if both repos are cloned side-by-side)

> **Path explanation:** `../../312826_Connectors` refers to the Connectors repository cloned at the same level as this Tools repository.
> 
> **Expected directory structure:**
> ```
> parent-folder/
> ├── 312826_Tools/          (this repository)
> │   └── poc/poc_auto_instrumentation_otel/
> └── 312826_Connectors/     (separate repository)
>     └── poc/poc_auto_instrumentation_otel/
> ```
> 
> **If viewing this PR standalone** (without the Connectors repo), find the Connectors POC at:
> - 🔗 **GitHub:** [312826_Connectors Repository](https://github.com/Accenture-NEU/312826_Connectors)

The Connectors POC README contains comprehensive documentation covering:
- How to replace original files with POC files
- Complete file mapping reference for all services (Connectors, Tools, Control Tower)
- Step-by-step testing procedures
- What changed in the POC
- Troubleshooting guide
- Links to main documentation

---

## Quick Reference - Tools Service Files

This directory contains the following POC files for Tools service:

| POC File | Original Location |
|----------|-------------------|
| `Dockerfile.api` | `312826_Tools/docker/Dockerfile.api` |
| `docker-compose.yml` | `312826_Tools/docker-compose.yml` |
| `otel-collector-config.yaml` | `312826_Tools/otel-collector-config.yaml` |
| `requirements.txt` | `312826_Tools/requirements.txt` |
| `main.py` | `312826_Tools/src/reinvention_ai_tools/main.py` |

---

## Quick Test

After copying files to original locations (see Connectors README for details):

```bash
# Start Tools service
cd 312826_Tools
docker-compose up -d

# Test Tools API
curl http://localhost:8000/health
```

---

**For detailed instructions, see:**
- **Local (if repos are side-by-side):** `312826_Connectors/poc/poc_auto_instrumentation_otel/README.md`
- **GitHub:** [312826_Connectors Repository](https://github.com/Accenture-NEU/312826_Connectors)
