# POC - OpenTelemetry Auto-Instrumentation (Tools Service)

**This directory contains working POC files for OpenTelemetry auto-instrumentation setup for Tools service**

---

## Documentation

**For complete setup instructions, file mappings, and testing procedures, please refer to:**

📖 **[Connectors POC README](../../312826_Connectors/poc/poc_auto_instrumentation_otel/README.md)**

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

**For detailed instructions, see:** `312826_Connectors/poc/poc_auto_instrumentation_otel/README.md`
