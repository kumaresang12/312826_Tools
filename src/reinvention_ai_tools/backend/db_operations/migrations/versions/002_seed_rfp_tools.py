"""seed rfp tool registrations and riai-sec tenant

Revision ID: 002_seed_rfp_tools
Revises: 001_add_notify_on_completion
Create Date: 2026-06-23

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "002_seed_rfp_tools"
down_revision: Union[str, None] = "001_add_notify_on_completion"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()

    # --- Tool: generateCumulativeSummary ---
    bind.exec_driver_sql(
        """
        INSERT INTO tool_registry (
            tool_id, version, registration_type,
            implementation_json, metadata_json,
            input_schema, output_schema, error_schema,
            status, registered_by, schema_uri, notify_on_completion
        ) VALUES (
            'tools.rfp.generateCumulativeSummary',
            '1.0.0',
            'standard',
            '{"registration_type":"standard","module":"reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_cumulative_summary.cumulative_summary","factory":"create_cumulative_summary_tool","factory_kwargs":{}}'::jsonb,
            '{"title":"RFP Cumulative Summary","description":"Generate a cumulative summary from a previous summary, chat history, and supporting documents.","domain":"rfp"}'::jsonb,
            '{"type":"object","additionalProperties":false,"required":["tenant_id","region","classification_context","idempotency_key","params"],"properties":{"tenant_id":{"type":"string","description":"Tenant identifier for artifact storage prefix.","default":"acme"},"region":{"type":"string","description":"Execution region."},"classification_context":{"type":"string","description":"Data classification context (e.g. CONFIDENTIAL, RESTRICTED)."},"idempotency_key":{"type":"string","description":"Idempotency key for safe retries."},"trace_id":{"type":["string","null"],"description":"Optional trace ID for observability.","default":null},"hub_run_id":{"type":["string","null"],"description":"Optional hub run ID.","default":null},"params":{"description":"Requires last_summary and chat_history. Supporting document URLs optional.","allOf":[{"type":"object","additionalProperties":false,"required":["last_summary","chat_history"],"properties":{"last_summary":{"type":"string","description":"Most recent summary to be cumulatively updated.","minLength":1},"chat_history":{"type":"array","description":"Chat context as [{role, content}] items.","items":{"type":"object","additionalProperties":true,"properties":{"role":{"type":"string"},"content":{"type":"string"}}}},"document_urls":{"type":"array","description":"Supporting document URLs or MinIO bucket/key paths.","items":{"type":"string","minLength":1}},"formatting_instructions":{"type":"string","description":"Optional formatting guidance for the summary."},"output_format":{"type":"string","enum":["txt"],"description":"Output file format (plain text).","default":"txt"},"filename":{"type":"string","description":"Output filename."},"summary_model":{"type":"string","description":"Optional summary model override."},"fallback_model":{"type":"string","description":"Optional fallback model if primary fails."},"temperature":{"type":"number","minimum":0,"maximum":1,"description":"LLM sampling temperature.","default":0.2},"max_tokens":{"type":"integer","minimum":512,"maximum":8000,"default":2500}}}]}}}'::jsonb,
            '{"type":"object","required":["tool_id","tool_version","schema_version","artifact_refs","lineage_record_id","metrics"],"properties":{"tool_id":{"type":"string","enum":["tools.rfp.generateCumulativeSummary"]},"tool_version":{"type":"string"},"schema_version":{"type":"string"},"artifact_refs":{"type":"array","items":{"type":"string"},"description":"References to generated artifacts (summary file URL/path)."},"lineage_record_id":{"type":"string"},"metrics":{"type":"object","additionalProperties":true,"required":["processing_status","final_output_type","source_counts","model_policy","coverage_report"],"properties":{"processing_status":{"type":"string","enum":["success","partial","failure"]},"final_output_type":{"type":"string","enum":["txt"]},"source_counts":{"type":"object","properties":{"chat_turns":{"type":"integer"},"documents":{"type":"integer"},"uploads":{"type":"integer"}}},"model_policy":{"type":"object","properties":{"summary_model":{"type":"string"},"fallback_model":{"type":"string"}}},"coverage_report":{"type":"object","properties":{"used_sources":{"type":"array","items":{"type":"string"}},"missing_sources":{"type":"array","items":{"type":"string"}},"low_confidence_topics":{"type":"array","items":{"type":"string"}}}},"output_path":{"type":"string"},"bucket":{"type":"string"},"key":{"type":"string"}}},"bucket":{"type":"string"},"key":{"type":"string"}}}'::jsonb,
            '{}'::jsonb,
            'active',
            'system_admin',
            'https://tools.reinvention.ai/schemas/tools.rfp.generateCumulativeSummary-v1.0.0.json',
            false
        ) ON CONFLICT (tool_id, version) DO NOTHING
        """
    )

    # --- Tool: generatePresentationClaudeSkills ---
    bind.exec_driver_sql(
        """
        INSERT INTO tool_registry (
            tool_id, version, registration_type,
            implementation_json, metadata_json,
            input_schema, output_schema, error_schema,
            status, registered_by, schema_uri, notify_on_completion
        ) VALUES (
            'tools.rfp.generatePresentationClaudeSkills',
            '1.0.0',
            'standard',
            '{"registration_type":"standard","module":"reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_presentation_claude_skills","factory":"create_claude_skills_presentation_tool","factory_kwargs":{}}'::jsonb,
            '{"title":"Claude Skills PPT Generator","description":"Generate a PPTX using Azure Foundry Claude skills from mixed inputs.","domain":"rfp"}'::jsonb,
            '{"type":"object","additionalProperties":false,"required":["tenant_id","region","classification_context","idempotency_key","params"],"properties":{"tenant_id":{"type":"string","description":"Tenant identifier for artifact storage prefix.","default":"acme"},"region":{"type":"string","description":"Execution region."},"classification_context":{"type":"string","description":"Data classification context (e.g. CONFIDENTIAL, RESTRICTED)."},"idempotency_key":{"type":"string","description":"Idempotency key for safe retries."},"trace_id":{"type":["string","null"],"description":"Optional trace ID for observability.","default":null},"hub_run_id":{"type":["string","null"],"description":"Optional hub run ID.","default":null},"params":{"description":"Provide at least one of: chat_history, agent_outputs, document_urls, document_uploads, image_inputs.","allOf":[{"type":"object","additionalProperties":false,"properties":{"chat_history":{"type":"array","description":"Chat context as [{role, content}] items.","items":{"type":"object","additionalProperties":true,"properties":{"role":{"type":"string"},"content":{"type":"string"}}}},"agent_outputs":{"description":"Agent outputs containing charts, flow/journey structures, and image references.","anyOf":[{"type":"object"},{"type":"array"}]},"document_urls":{"type":"array","description":"Document URLs or MinIO bucket/key paths.","items":{"type":"string","minLength":1}},"document_uploads":{"type":"array","description":"Uploaded documents as base64.","items":{"type":"object","additionalProperties":false,"required":["filename","content_base64"],"properties":{"filename":{"type":"string","minLength":1},"content_base64":{"type":"string","minLength":1},"content_type":{"type":"string"},"source_label":{"type":"string"}}}},"image_inputs":{"type":"array","description":"Image inputs by URL or base64.","items":{"type":"object","additionalProperties":false,"properties":{"url":{"type":"string"},"content_base64":{"type":"string"},"content_type":{"type":"string"},"filename":{"type":"string"}},"anyOf":[{"required":["url"]},{"required":["content_base64"]}]}},"template_path":{"type":"string","description":"Optional explicit template path (.pptx/.potx)."},"template_url":{"type":"string","description":"Optional template URL or MinIO path."},"template_upload":{"type":"object","additionalProperties":false,"required":["filename","content_base64"],"properties":{"filename":{"type":"string","minLength":1},"content_base64":{"type":"string","minLength":1},"content_type":{"type":"string"}}},"filename":{"type":"string","description":"Output PPTX filename.","default":"claude_skills_presentation.pptx"},"tenant_id":{"type":"string","description":"Optional tenant override used in tool logic.","default":"acme"},"model":{"type":"string","description":"Claude model override for Foundry (default from env)."},"temperature":{"type":"number","minimum":0,"maximum":1,"description":"LLM sampling temperature.","default":0.4},"max_tokens":{"type":"integer","minimum":512,"maximum":8000,"default":4096},"custom_skill_id":{"type":"string","description":"Custom Claude skill ID override."},"custom_skill_version":{"type":"string","description":"Custom Claude skill version override."}}},{"anyOf":[{"required":["chat_history"]},{"required":["agent_outputs"]},{"required":["document_urls"]},{"required":["document_uploads"]},{"required":["image_inputs"]}]}]}}}'::jsonb,
            '{"type":"object","required":["tool_id","tool_version","schema_version","artifact_refs","lineage_record_id","metrics"],"properties":{"tool_id":{"type":"string","enum":["tools.rfp.generatePresentationClaudeSkills"]},"tool_version":{"type":"string"},"schema_version":{"type":"string"},"artifact_refs":{"type":"array","items":{"type":"string"},"description":"References to generated artifacts (final PPT URL/path)."},"lineage_record_id":{"type":"string"},"metrics":{"type":"object","additionalProperties":true,"required":["processing_status","final_output_type","source_counts","model_policy","coverage_report"],"properties":{"processing_status":{"type":"string","enum":["success","partial","failure"]},"final_output_type":{"type":"string","enum":["pptx"]},"source_counts":{"type":"object","properties":{"chat_turns":{"type":"integer"},"agent_outputs":{"type":"integer"},"documents":{"type":"integer"},"uploads":{"type":"integer"},"images":{"type":"integer"}}},"model_policy":{"type":"object","properties":{"model":{"type":"string"},"custom_skill_id":{"type":"string"},"custom_skill_version":{"type":"string"}}},"coverage_report":{"type":"object","properties":{"used_sources":{"type":"array","items":{"type":"string"}},"missing_sources":{"type":"array","items":{"type":"string"}},"low_confidence_topics":{"type":"array","items":{"type":"string"}}}},"filename":{"type":"string"},"slides_created":{"type":"integer"},"title":{"type":"string"},"output_path":{"type":"string"},"artifact_storage_prefix":{"type":"string"},"bucket":{"type":"string"},"key":{"type":"string"},"template_used":{"type":"boolean"},"resolved_template_path":{"type":"string"},"inference_marking":{"type":"object","properties":{"enabled":{"type":"boolean"},"inferred_statements":{"type":"integer"}}},"evidence_stats":{"type":"object","properties":{"evidence_items_count":{"type":"integer"},"claims_extracted":{"type":"integer"}}},"skills_used":{"type":"array","items":{"type":"string"}}}},"bucket":{"type":"string"},"key":{"type":"string"}}}'::jsonb,
            '{}'::jsonb,
            'active',
            'system_admin',
            'https://tools.reinvention.ai/schemas/tools.rfp.generatePresentationClaudeSkills-v1.0.0.json',
            true
        ) ON CONFLICT (tool_id, version) DO NOTHING
        """
    )

    # --- Tool: generateSummary ---
    bind.exec_driver_sql(
        """
        INSERT INTO tool_registry (
            tool_id, version, registration_type,
            implementation_json, metadata_json,
            input_schema, output_schema, error_schema,
            status, registered_by, schema_uri, notify_on_completion
        ) VALUES (
            'tools.rfp.generateSummary',
            '1.0.0',
            'standard',
            '{"registration_type":"standard","module":"reinvention_ai_tools.mcp_server.tools_jtbd.correlated_summary","factory":"create_correlated_summary_tool","factory_kwargs":{}}'::jsonb,
            '{"title":"RFP Generate Summary","description":"Generate a proposal PPTX from chat history, agent outputs, and MinIO document URLs. Three inputs; LLM creates structured summaries and a 14-slide corporate proposal deck. Supported docs: doc/docx, xls/xlsx, pdf, text, csv, md.","domain":"rfp"}'::jsonb,
            '{"type":"object","additionalProperties":false,"required":["tenant_id","region","classification_context","idempotency_key","params"],"properties":{"tenant_id":{"type":"string","description":"Tenant identifier for artifact storage prefix.","default":"acme"},"region":{"type":"string","description":"Execution region."},"classification_context":{"type":"string","description":"Data classification context (e.g. CONFIDENTIAL, RESTRICTED)."},"idempotency_key":{"type":"string","description":"Idempotency key for safe retries."},"trace_id":{"type":["string","null"],"description":"Optional trace ID for observability.","default":null},"hub_run_id":{"type":["string","null"],"description":"Optional hub run ID.","default":null},"params":{"description":"Provide at least one of: chat_history, agent_outputs, document_urls.","allOf":[{"type":"object","additionalProperties":false,"properties":{"chat_history":{"type":"array","description":"Chat context as [{role, content}] items.","items":{"type":"object","additionalProperties":true,"properties":{"role":{"type":"string"},"content":{"type":"string"}}}},"agent_outputs":{"description":"Agent outputs containing charts, flow/journey structures, and image references.","anyOf":[{"type":"object"},{"type":"array"}]},"document_urls":{"type":"array","description":"MinIO URLs for documents (doc/docx, xls/xlsx, pdf, text, csv, md).","items":{"type":"string","minLength":1}},"filename":{"type":"string","description":"Output PPTX filename.","default":"proposal_summary.pptx"},"template_path":{"type":"string","description":"Optional explicit template path (.pptx/.potx). If omitted, default template discovery is used."},"tenant_id":{"type":"string","description":"Optional tenant override used in tool logic.","default":"acme"},"extract_model":{"type":"string","description":"Optional extraction model override for map-step evidence claim extraction."},"synthesis_model":{"type":"string","description":"Optional synthesis model override for reduce-step correlated summary generation."},"fallback_model":{"type":"string","description":"Optional fallback text model if multimodal extraction/synthesis fails."},"temperature":{"type":"number","minimum":0,"maximum":1,"description":"LLM sampling temperature. Uses LLM_TEMPERATURE env when omitted. Some models (e.g. Azure GPT-5) only support 1.","default":1},"max_tokens":{"type":"integer","minimum":512,"maximum":8000,"default":2500}}},{"anyOf":[{"required":["chat_history"]},{"required":["agent_outputs"]},{"required":["document_urls"]}]}]}}}'::jsonb,
            '{"type":"object","required":["tool_id","tool_version","schema_version","artifact_refs","lineage_record_id","metrics"],"properties":{"tool_id":{"type":"string","enum":["tools.rfp.generateSummary"]},"tool_version":{"type":"string"},"schema_version":{"type":"string"},"artifact_refs":{"type":"array","items":{"type":"string"},"description":"References to generated artifacts, including final PPT URL/path and optional summary JSON URL/path."},"lineage_record_id":{"type":"string"},"metrics":{"type":"object","additionalProperties":true,"required":["processing_status","final_output_type","source_counts","model_policy","coverage_report"],"properties":{"processing_status":{"type":"string","enum":["success","partial","failure"]},"final_output_type":{"type":"string","enum":["pptx"]},"source_counts":{"type":"object","properties":{"chat_turns":{"type":"integer"},"agent_outputs":{"type":"integer"},"documents":{"type":"integer"}}},"model_policy":{"type":"object","properties":{"extract_model":{"type":"string"},"synthesis_model":{"type":"string"},"fallback_model":{"type":"string"}}},"coverage_report":{"type":"object","properties":{"used_sources":{"type":"array","items":{"type":"string"}},"missing_sources":{"type":"array","items":{"type":"string"}},"low_confidence_topics":{"type":"array","items":{"type":"string"}}}},"correlated_summary":{"type":"object","additionalProperties":true},"ppt_payload":{"type":"array","items":{"type":"object","additionalProperties":true}},"bucket":{"type":"string"},"key":{"type":"string"},"output_path":{"type":"string"},"summary_artifact":{"type":"object","additionalProperties":true}}},"bucket":{"type":"string"},"key":{"type":"string"}}}'::jsonb,
            '{}'::jsonb,
            'active',
            'system_admin',
            'https://tools.reinvention.ai/schemas/tools.rfp.generateSummary-v1.0.0.json',
            false
        ) ON CONFLICT (tool_id, version) DO NOTHING
        """
    )

    # --- Tenant: riai-sec ---
    bind.exec_driver_sql(
        """
        INSERT INTO tenant_settings (
            tenant_id,
            tool_allowlist,
            max_tokens_per_day,
            max_artifacts_per_day,
            max_exports_per_day,
            kill_switch_enabled
        ) VALUES (
            'riai-sec',
            ARRAY['*'],
            1000000,
            1000,
            100,
            false
        ) ON CONFLICT (tenant_id) DO NOTHING
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DELETE FROM tool_registry
        WHERE (tool_id = 'tools.rfp.generateCumulativeSummary' AND version = '1.0.0')
           OR (tool_id = 'tools.rfp.generatePresentationClaudeSkills' AND version = '1.0.0')
           OR (tool_id = 'tools.rfp.generateSummary' AND version = '1.0.0')
        """
    )
    op.execute("DELETE FROM tenant_settings WHERE tenant_id = 'riai-sec'")
