import sys
import os

# Add current directory to path
sys.path.append(os.getcwd())

try:
    from reinvention_ai_tools.backend.api_endpoints import artifacts, lineage, admin, mcp, events
    print("Artifacts router:", getattr(artifacts, 'router', 'MISSING'))
    print("Lineage router:", getattr(lineage, 'router', 'MISSING'))
    print("Admin router:", getattr(admin, 'router', 'MISSING'))
    print("MCP router:", getattr(mcp, 'router', 'MISSING'))
    print("Events router:", getattr(events, 'router', 'MISSING'))
    print("All imports successful!")
except Exception as e:
    print(f"Import failed: {e}")
    import traceback
    traceback.print_exc()

