# Template assets for `tools.rfp.generateSummary`

Drop `.potx` or `.pptx` files here to provide a default PowerPoint template that
`reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_summary` will
automatically load when a `template_path` is not supplied. The tool searches
`mcp_server/tools_jtbd/tool_rfp_generate_summary/template/` for the first
`.potx` or `.pptx` file and uses it to preserve your title slide and styles.

Keep only production-ready templates in this directory. If you have multiple
templates, the tool will pick the first match sorted by name, so prefix
filenames if you need to control precedence (for example `00-brand.potx`).
