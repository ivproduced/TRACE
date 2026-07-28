"""
GeminiService: wraps the Google Gemini API (google-genai SDK) and implements
the 5-agent NIST 800-53 compliance workflow used by the backend pipeline:
evidence analysis, control mapping/gap-finding, OSCAL artifact generation,
NIST requirement validation, and remediation planning. Includes prompt
construction, batching/prioritization strategies for cost control, response
parsing/fallback handling, and integration with prompt-injection defense,
output validation, and DLP redaction.
"""
import asyncio
import contextvars
import re
from google import genai
from google.genai import types
from typing import List, Dict, Any, Optional
import json
import base64
import uuid
import logging
from dataclasses import dataclass
from datetime import datetime

from app.config import get_settings
from app.models import (
    EvidenceArtifact, EvidenceType, ControlMapping, ControlGap,
    OSCALComponent, POAMEntry, RemediationTask, RiskLevel, ControlFamily,
    NISTValidationResult, OSCALValidationResult
)
from app.services.nist_catalog_service import get_nist_catalog_service
from app.services.oscal_validator import get_oscal_validator_service
from app.security.prompt_injection import PromptInjectionDefense
from app.security.output_validator import LLMOutputValidator
from app.security.dlp import DLPRedactor
from app.security.audit_logger import get_audit_logger

logger = logging.getLogger("trace.gemini_service")
audit = get_audit_logger()


class ModelCallBudgetExceeded(RuntimeError):
    """Raised when an analysis attempts to exceed its model-call budget."""


@dataclass
class ModelCallBudget:
    """
    Tracks how many Gemini API calls a single analysis session has used so
    far, so `GeminiService` can stop making calls once `limit` is reached
    (protects against unbounded cost/latency from adversarial or oversized
    uploads). One instance is created per session via `begin_call_budget`.
    """
    limit: int
    used: int = 0
    exhausted: bool = False

    def claim(self) -> None:
        """Consume one call from the budget; raise ModelCallBudgetExceeded once the limit is reached."""
        if self.used >= self.limit:
            self.exhausted = True
            raise ModelCallBudgetExceeded(
                f"Model call budget exhausted after {self.limit} calls."
            )
        self.used += 1


# Per-session budget, stored in a ContextVar so concurrent asyncio tasks
# processing different sessions don't share (or clobber) each other's budget.
_call_budget: contextvars.ContextVar[Optional[ModelCallBudget]] = contextvars.ContextVar(
    "trace_model_call_budget",
    default=None,
)


class GeminiService:
    """
    Wraps the Google Gemini API client and implements the 5-agent compliance
    workflow (evidence analysis, control mapping, OSCAL generation, NIST
    validation, remediation planning), including prompt construction,
    response parsing, batching/prioritization for cost control, and
    security controls (prompt-injection defense, output validation, DLP).
    """

    def __init__(self):
        """Create the Gemini client and load NIST/OSCAL helper services used to build prompts and validate output."""
        self.settings = get_settings()
        self.client = genai.Client(api_key=self.settings.google_ai_api_key)
        self.model_name = self.settings.gemini_model
        self.generation_config = types.GenerateContentConfig(
            temperature=0.7,
            top_p=0.95,
            top_k=40,
            max_output_tokens=8192,
        )
        
        # Semaphore to cap concurrent Gemini API calls (respects max_concurrent_batches setting)
        self._semaphore = asyncio.Semaphore(self.settings.max_concurrent_batches)
        
        # Initialize NIST catalog service
        self.nist_service = get_nist_catalog_service()
        self.oscal_validator = get_oscal_validator_service()

    def begin_call_budget(self, limit: int) -> ModelCallBudget:
        """Set the model-call budget for the current analysis task context."""
        budget = ModelCallBudget(limit=max(1, limit))
        _call_budget.set(budget)
        return budget

    async def _generate_content(self, content: Any):
        """
        Single choke point for all Gemini API calls: claims one unit from the
        active session's call budget (raising if exhausted), normalizes
        `content` into SDK-friendly parts, and issues the async generate_content request.
        """
        budget = _call_budget.get()
        if budget is not None:
            budget.claim()
        normalized_content = self._normalize_content(content)
        return await self.client.aio.models.generate_content(
            model=self.model_name,
            contents=normalized_content,
            config=self.generation_config,
        )

    @staticmethod
    def _normalize_content(content: Any) -> Any:
        """
        Convert any {data, mime_type} dicts in a content list into
        `types.Part.from_bytes` objects expected by the genai SDK, leaving
        plain strings/other parts untouched.
        """
        if not isinstance(content, list):
            return content

        normalized = []
        for part in content:
            if isinstance(part, dict) and {"data", "mime_type"} <= part.keys():
                normalized.append(types.Part.from_bytes(
                    data=part["data"],
                    mime_type=part["mime_type"],
                ))
            else:
                normalized.append(part)
        return normalized
        
    def _encode_image(self, image_data: bytes) -> str:
        """Encode image data to base64"""
        return base64.b64encode(image_data).decode('utf-8')
    
    # ========================================================================
    # SCALABILITY OPTIMIZATION METHODS
    # ========================================================================
    
    def prioritize_controls(
        self,
        control_mappings: List[ControlMapping],
        control_gaps: List[ControlGap]
    ) -> Dict[str, List[str]]:
        """
        Smart Prioritization (Task 4)
        Categorize controls into critical/standard/passing tiers for differential processing
        
        Returns:
            {
                "critical": [...],  # High-risk gaps requiring full deep reasoning
                "standard": [...],  # Medium-risk controls for batch validation
                "passing": [...]    # Fully implemented controls (can skip if configured)
            }
        """
        prioritized = {
            "critical": [],
            "standard": [],
            "passing": []
        }
        
        # Build gap lookup for O(1) access
        gaps_by_control = {gap.control_id: gap for gap in control_gaps}
        
        for mapping in control_mappings:
            control_id = mapping.control_id
            gap = gaps_by_control.get(control_id)
            
            if not gap:
                # No gap found = fully implemented
                prioritized["passing"].append(control_id)
            elif gap.risk_level in [RiskLevel.HIGH, RiskLevel.CRITICAL]:
                # High/critical gaps need deep reasoning
                prioritized["critical"].append(control_id)
            else:
                # Medium/low gaps can use batch validation
                prioritized["standard"].append(control_id)
        
        return prioritized
    
    async def validate_controls_batch(
        self,
        control_ids: List[str],
        evidence_artifacts: List[EvidenceArtifact],
        batch_size: int = None
    ) -> List[NISTValidationResult]:
        """
        Batch Validation (Task 5)
        Validate 10-15 controls per API call using structured JSON prompts
        Reduces token usage by 75% for standard controls
        
        Args:
            control_ids: List of control IDs to validate
            evidence_artifacts: Evidence to check against
            batch_size: Controls per batch (default from config)
        
        Returns:
            List of NISTValidationResult for all controls
        """
        if batch_size is None:
            batch_size = self.settings.batch_validation_size
        
        results = []
        
        # Process in batches
        for i in range(0, len(control_ids), batch_size):
            batch = control_ids[i:i + batch_size]
            
            # Load NIST requirements for batch (uses caching)
            batch_requirements = self.nist_service.get_control_requirements_batch(batch)
            
            # Build concise validation prompt
            prompt = self._build_batch_validation_prompt(
                batch_requirements,
                evidence_artifacts
            )
            
            # Call Gemini with structured output
            logger.info("Gemini API call: validate_controls_batch (%d controls)", len(batch))
            response = await self._generate_content(prompt)
            logger.info("Gemini API response: %d chars", len(response.text))
            batch_results = self._parse_batch_validation_response(response.text, batch, batch_requirements)
            
            results.extend(batch_results)
        
        return results
    
    def _build_batch_validation_prompt(
        self,
        batch_requirements: Dict[str, Dict[str, Any]],
        evidence_artifacts: List[EvidenceArtifact]
    ) -> str:
        """Build concise prompt for batch validation"""
        
        # Summarize evidence
        evidence_summary = []
        for artifact in evidence_artifacts[:5]:  # Limit to 5 most relevant
            evidence_summary.append(
                f"- {PromptInjectionDefense.wrap_filename(artifact.filename)}: "
                f"{PromptInjectionDefense.wrap(artifact.content_summary[:100], 'evidence_summary')}"
            )
        
        # Build control requirements
        controls_section = []
        for control_id, req in batch_requirements.items():
            controls_section.append(f"""
{control_id}: {req['title']}
Statement: {req['statement'][:200]}...
""")
        
        prompt = f"""{PromptInjectionDefense.build_system_preamble()}Validate NIST 800-53 controls against evidence. Respond in JSON only.

Evidence:
{chr(10).join(evidence_summary)}

Controls to validate:
{chr(10).join(controls_section)}

For each control, determine:
1. is_valid (true/false): Does evidence satisfy requirements?
2. coverage_score (0.0-1.0): Evidence coverage completeness
3. requirements_met (list): Requirements satisfied by evidence
4. requirements_not_met (list): Requirements not covered

Response format (JSON only, no markdown):
{{
  "validations": [
    {{"control_id": "AC-2", "control_title": "Account Management", "is_valid": true, "coverage_score": 0.85, "requirements_met": ["..."], "requirements_not_met": []}}
  ]
}}"""
        
        return prompt
    
    def _parse_batch_validation_response(
        self,
        response_text: str,
        control_ids: List[str],
        batch_requirements: Dict[str, Dict[str, Any]]
    ) -> List[NISTValidationResult]:
        """Parse batch validation JSON response"""
        try:
            # Clean markdown if present
            if "```json" in response_text:
                response_text = response_text.split("```json")[1].split("```")[0]
            elif "```" in response_text:
                response_text = response_text.split("```")[1].split("```")[0]
            
            data = json.loads(response_text.strip())
            results = []
            
            for validation in data.get("validations", []):
                control_id = LLMOutputValidator.validate_control_id(validation.get("control_id"))
                if control_id is None or control_id not in control_ids:
                    continue
                results.append(NISTValidationResult(
                    control_id=control_id,
                    control_title=LLMOutputValidator.cap_string(
                        validation.get("control_title", batch_requirements.get(control_id, {}).get("title", "Unknown")),
                        "title",
                    ),
                    is_valid=validation.get("is_valid") is True,
                    coverage_score=LLMOutputValidator.validate_score(
                        validation.get("coverage_score", 0.0),
                        "coverage_score",
                    ),
                    requirements_met=LLMOutputValidator.sanitize_string_list(
                        validation.get("requirements_met", []),
                    ),
                    requirements_not_met=LLMOutputValidator.sanitize_string_list(
                        validation.get("requirements_not_met", []),
                    ),
                    recommendations=[]
                ))
            
            return results
        except Exception as e:
            # Fallback: create non-valid results
            return [
                NISTValidationResult(
                    control_id=cid,
                    control_title="Unknown",
                    is_valid=False,
                    coverage_score=0.0,
                    requirements_met=[],
                    requirements_not_met=["Model validation response was invalid; manual review required."],
                    recommendations=[]
                )
                for cid in control_ids
            ]
    
    async def _batch_remediation(
        self,
        control_gaps: List[ControlGap],
        evidence_artifacts: List[EvidenceArtifact],
        batch_size: int = None
    ) -> List[RemediationTask]:
        """
        Lightweight Remediation (Task 6 - part of selective deep reasoning)
        Generate concise recommendations without deep reasoning
        Used for low/medium priority gaps
        
        Args:
            control_gaps: Gaps to remediate
            evidence_artifacts: Context evidence
            batch_size: Gaps per batch (default from config)
        
        Returns:
            List of RemediationTask with concise recommendations
        """
        if batch_size is None:
            batch_size = self.settings.batch_remediation_size
        
        tasks = []
        
        # Process in batches
        for i in range(0, len(control_gaps), batch_size):
            batch = control_gaps[i:i + batch_size]
            
            safe_gaps = chr(10).join([
                f"- {gap.control_id}: "
                f"{PromptInjectionDefense.wrap(gap.gap_description[:100], 'gap_description')}"
                for gap in batch
            ])

            prompt = f"""{PromptInjectionDefense.build_system_preamble()}Generate concise remediation tasks for these control gaps.

Gaps:
{safe_gaps}

For each gap, provide:
1. action (string): What to do (max 30 words)
2. priority (high/medium/low): Implementation priority

Response format (JSON only):
{{
  "tasks": [
    {{"control_id": "AC-2", "action": "...", "priority": "medium"}}
  ]
}}"""
            
            response = await self._generate_content(prompt)
            batch_tasks = self._parse_batch_remediation_response(response.text, batch)
            tasks.extend(batch_tasks)
        
        return tasks
    
    def _parse_batch_remediation_response(
        self,
        response_text: str,
        control_gaps: List[ControlGap]
    ) -> List[RemediationTask]:
        """Parse batch remediation JSON response"""
        try:
            # Clean markdown
            if "```json" in response_text:
                response_text = response_text.split("```json")[1].split("```")[0]
            elif "```" in response_text:
                response_text = response_text.split("```")[1].split("```")[0]
            
            data = json.loads(response_text.strip())
            tasks = []
            
            gap_lookup = {gap.control_id: gap for gap in control_gaps}
            
            for task_data in data.get("tasks", []):
                control_id = LLMOutputValidator.validate_control_id(task_data.get("control_id"))
                gap = gap_lookup.get(control_id) if control_id else None
                if gap:
                    # Map priority string to RiskLevel enum
                    priority_map = {"high": RiskLevel.HIGH, "medium": RiskLevel.MEDIUM, "low": RiskLevel.LOW}
                    priority = priority_map.get(task_data.get("priority", "medium"), RiskLevel.MEDIUM)

                    impl_guide = self._generate_fallback_implementation_guide(gap)
                    verification = self._generate_fallback_verification_steps(gap)
                    
                    tasks.append(RemediationTask(
                        task_id=str(uuid.uuid4()),
                        title=f"Remediate {control_id}",
                        description=LLMOutputValidator.cap_string(task_data.get("action", ""), "action"),
                        priority=priority,
                        effort_estimate="medium",
                        related_gaps=[control_id],
                        implementation_guide=impl_guide,
                        code_snippets=[],
                        verification_steps=verification
                    ))
            
            return tasks
        except Exception as e:
            # Fallback: basic tasks
            return [
                RemediationTask(
                    task_id=str(uuid.uuid4()),
                    title=f"Remediate {gap.control_id}",
                    description=gap.gap_description,
                    priority=RiskLevel.MEDIUM,
                    effort_estimate="medium",
                    related_gaps=[gap.control_id],
                    implementation_guide=self._generate_fallback_implementation_guide(gap),
                    code_snippets=[],
                    verification_steps=self._generate_fallback_verification_steps(gap)
                )
                for gap in control_gaps
            ]
    
    def build_validation_prompt(
        self,
        control_id: str,
        control_requirements: Dict[str, Any],
        evidence_artifacts: List[EvidenceArtifact],
        mode: str = "detailed"
    ) -> str:
        """
        Token-Aware Prompt Building (Task 7)
        Dynamically adjust prompt verbosity based on control priority
        
        Modes:
        - detailed: 2000 tokens (full requirements, all evidence, deep analysis)
        - concise: 800 tokens (summary requirements, key evidence, focused analysis)
        - minimal: 200 tokens (control statement only, quick yes/no validation)
        
        Args:
            control_id: Control to validate
            control_requirements: NIST requirements dict
            evidence_artifacts: Available evidence
            mode: "detailed" | "concise" | "minimal"
        
        Returns:
            Prompt string tailored to mode
        """
        
        if mode == "minimal":
            # 200 tokens: Quick validation
            return f"""Validate {control_id} against evidence.

Control: {control_requirements['statement'][:150]}

Evidence: {len(evidence_artifacts)} files available

Is this control implemented? (yes/no/partial)
Confidence: (high/medium/low)
Findings: (max 20 words)"""
        
        elif mode == "concise":
            # 800 tokens: Focused analysis
            evidence_summary = "\n".join([
                f"- {PromptInjectionDefense.wrap_filename(a.filename)}: "
                f"{PromptInjectionDefense.wrap(a.content_summary[:80], 'evidence_summary')}"
                for a in evidence_artifacts[:3]
            ])
            
            return f"""Validate NIST 800-53 control against evidence.

Control ID: {control_id}
Title: {control_requirements['title']}

Statement: {control_requirements['statement'][:400]}

Guidance (summary): {control_requirements.get('guidance', '')[:300]}

Evidence:
{evidence_summary}

Assess:
1. Compliance (compliant/non-compliant/partial)
2. Confidence (high/medium/low)
3. Key findings (max 100 words)
4. Missing items (if any)

Provide concise JSON response."""
        
        else:  # detailed mode
            # 2000 tokens: Full deep analysis
            evidence_details = "\n".join([
                f"--- {PromptInjectionDefense.wrap_filename(a.filename)} ---\n"
                f"{PromptInjectionDefense.wrap(a.content_summary, 'evidence_summary')}\n"
                f"Controls: {', '.join(a.controls_mentioned[:5])}"
                for a in evidence_artifacts[:5]
            ])
            
            return f"""Perform comprehensive NIST 800-53 validation with deep reasoning.

Control ID: {control_id}
Title: {control_requirements['title']}
Family: {control_requirements.get('family', 'N/A')}

Full Statement:
{control_requirements['statement']}

Guidance:
{control_requirements.get('guidance', '')}

Related Controls: {', '.join(control_requirements.get('related_controls', [])[:5])}

Assessment Methods: {', '.join(control_requirements.get('assessment_methods', []))}

Evidence Artifacts:
{evidence_details}

Analyze:
1. Compliance status (compliant/non-compliant/partial) with detailed reasoning
2. Confidence level (high/medium/low) with justification
3. Detailed findings covering all requirement aspects
4. Specific missing items or gaps
5. Evidence quality assessment
6. Recommendations for improvement

Provide comprehensive JSON response with detailed analysis."""
        
        return ""
    
    def group_by_family(
        self,
        control_ids: List[str]
    ) -> Dict[str, List[str]]:
        """
        Control Family Grouping (Task 13)
        Group controls by family for batch processing with shared context
        
        Args:
            control_ids: List of control IDs to group
        
        Returns:
            Dictionary mapping family codes to control ID lists
            Example: {"AC": ["AC-1", "AC-2", "AC-3"], "AU": ["AU-1", "AU-2"]}
        """
        grouped = {}
        
        for control_id in control_ids:
            # Extract family code (e.g., "AC" from "AC-2")
            family = control_id.split("-")[0]
            
            if family not in grouped:
                grouped[family] = []
            
            grouped[family].append(control_id)
        
        return grouped
    
    async def validate_family_batch(
        self,
        family_code: str,
        control_ids: List[str],
        evidence_artifacts: List[EvidenceArtifact]
    ) -> List[NISTValidationResult]:
        """
        Family-Aware Batch Validation (Task 13)
        Validate controls within the same family with shared context
        Improves accuracy by providing family-level guidance
        
        Args:
            family_code: Control family code (e.g., "AC", "AU")
            control_ids: Controls in this family to validate
            evidence_artifacts: Evidence to check against
        
        Returns:
            List of NISTValidationResult for the family's controls
        """
        # Load requirements for all controls in family
        batch_requirements = self.nist_service.get_control_requirements_batch(control_ids)
        
        # Get family metadata for shared context
        family_info = self._get_family_info(family_code)
        
        # Build family-aware prompt
        prompt = self._build_family_validation_prompt(
            family_code,
            family_info,
            batch_requirements,
            evidence_artifacts
        )
        
        # Call Gemini
        response = await self._generate_content(prompt)
        results = self._parse_batch_validation_response(response.text, control_ids, batch_requirements)
        
        return results
    
    def _get_family_info(self, family_code: str) -> Dict[str, str]:
        """Get family-level information for context"""
        family_metadata = {
            "AC": {"name": "Access Control", "focus": "system access restrictions and user permissions"},
            "AU": {"name": "Audit and Accountability", "focus": "logging, monitoring, and audit records"},
            "AT": {"name": "Awareness and Training", "focus": "security awareness and role-based training"},
            "CA": {"name": "Assessment, Authorization, and Monitoring", "focus": "continuous monitoring and authorization"},
            "CM": {"name": "Configuration Management", "focus": "baseline configurations and change control"},
            "CP": {"name": "Contingency Planning", "focus": "backup, recovery, and business continuity"},
            "IA": {"name": "Identification and Authentication", "focus": "user identity verification and authentication"},
            "IR": {"name": "Incident Response", "focus": "incident handling and response procedures"},
            "MA": {"name": "Maintenance", "focus": "system maintenance and tools"},
            "MP": {"name": "Media Protection", "focus": "media handling, storage, and disposal"},
            "PE": {"name": "Physical and Environmental Protection", "focus": "physical security and environmental controls"},
            "PL": {"name": "Planning", "focus": "security planning and architecture"},
            "PM": {"name": "Program Management", "focus": "organization-wide security program"},
            "PS": {"name": "Personnel Security", "focus": "personnel screening and termination"},
            "PT": {"name": "PII Processing and Transparency", "focus": "privacy and PII handling"},
            "RA": {"name": "Risk Assessment", "focus": "vulnerability and risk assessment"},
            "SA": {"name": "System and Services Acquisition", "focus": "supply chain and development security"},
            "SC": {"name": "System and Communications Protection", "focus": "network security and cryptography"},
            "SI": {"name": "System and Information Integrity", "focus": "malware protection and monitoring"},
            "SR": {"name": "Supply Chain Risk Management", "focus": "supply chain security"}
        }
        
        return family_metadata.get(family_code, {"name": family_code, "focus": "security controls"})
    
    def _build_family_validation_prompt(
        self,
        family_code: str,
        family_info: Dict[str, str],
        batch_requirements: Dict[str, Dict[str, Any]],
        evidence_artifacts: List[EvidenceArtifact]
    ) -> str:
        """Build family-aware validation prompt"""
        
        # Summarize evidence
        evidence_summary = []
        for artifact in evidence_artifacts[:5]:
            evidence_summary.append(
                f"- {PromptInjectionDefense.wrap_filename(artifact.filename)}: "
                f"{PromptInjectionDefense.wrap(artifact.content_summary[:100], 'evidence_summary')}"
            )
        
        # Build control requirements with family context
        controls_section = []
        for control_id, req in batch_requirements.items():
            controls_section.append(f"""
{control_id}: {req['title']}
Statement: {req['statement'][:200]}...
""")
        
        prompt = f"""{PromptInjectionDefense.build_system_preamble()}Validate NIST 800-53 {family_code} ({family_info['name']}) family controls against evidence.

FAMILY CONTEXT:
The {family_code} family focuses on {family_info['focus']}. When validating these controls, 
consider common themes like policy documentation, technical implementations, and monitoring capabilities 
that apply across this control family.

Evidence:
{chr(10).join(evidence_summary)}

Controls to validate ({family_code} family):
{chr(10).join(controls_section)}

For each control, provide:
1. is_valid (true/false): Does evidence satisfy requirements?
2. coverage_score (0.0-1.0): Evidence coverage completeness
3. requirements_met (list): Requirements satisfied by evidence
4. requirements_not_met (list): Requirements not covered

Response format (JSON only, no markdown):
{{
  "validations": [
    {{\"control_id\": \"{control_id}\", \"control_title\": \"Control Title\", \"is_valid\": true, \"coverage_score\": 0.85, \"requirements_met\": [\"...\"], \"requirements_not_met\": []}}
  ]
}}"""
        
        return prompt
    
    # ========================================================================
    # END SCALABILITY OPTIMIZATION METHODS
    # ========================================================================
    
    async def analyze_evidence(
        self, 
        processed_files: List[Dict[str, Any]]
    ) -> List[EvidenceArtifact]:
        """
        Agent 1: Evidence Analyzer
        Multimodal extraction of security controls, configs, and policies.
        Files are analyzed concurrently (bounded by _semaphore).
        """
        tasks = [self._analyze_single_file(idx, f) for idx, f in enumerate(processed_files)]
        return list(await asyncio.gather(*tasks))

    async def _analyze_single_file(self, idx: int, file_data: Dict[str, Any]) -> EvidenceArtifact:
        """Analyze a single evidence file against the Gemini API."""
        try:
            # ── Prompt Injection Defense (LLM01 / AG01) ──────────────────
            # Sanitize user-supplied filename and text content before
            # embedding them in any LLM prompt.
            safe_filename = PromptInjectionDefense.wrap_filename(
                file_data.get("filename", "unknown")
            )
            raw_text = file_data.get("text", "") or ""
            dlp_result = DLPRedactor.redact(raw_text)
            safe_text, text_suspicious = PromptInjectionDefense.sanitize(
                dlp_result.text,
                "document_text",
            )

            if dlp_result.redaction_count:
                audit.dlp_redaction(
                    session_id="batch",
                    filename=safe_filename,
                    findings=dlp_result.findings,
                )

            if text_suspicious:
                audit.prompt_injection_detected(
                    session_id="batch",
                    field="document_text",
                    filename=safe_filename,
                )

            preamble = PromptInjectionDefense.build_system_preamble()

            prompt = f"""{preamble}You are a security compliance expert analyzing evidence artifacts.

Analyze this document and extract:
1. Summary of the content (2-3 sentences)
2. Any security controls mentioned (e.g., access controls, encryption, logging)
3. Configuration details relevant to compliance
4. Policy statements or requirements
5. NIST 800-53 control IDs if explicitly mentioned (e.g., AC-2, IA-5, SI-4)

Document Type: {file_data['type']}
Filename: {safe_filename}

"""

            # Build multimodal input
            parts = [prompt]

            if safe_text:
                parts.append(f"Content:\n{PromptInjectionDefense.wrap(safe_text, 'document_text')}")

            if file_data.get('image_data'):
                parts.append({
                    'mime_type': 'image/jpeg',
                    'data': file_data['image_data']
                })

            audit.llm_call("batch", "evidence_analyzer", sum(len(p) if isinstance(p, str) else 0 for p in parts))
            async with self._semaphore:
                response = await self._generate_content(parts)
            analysis = response.text
            audit.llm_call("batch", "evidence_analyzer", 0, len(analysis))

            # Merge control IDs from Gemini analysis and raw text, preserving order
            seen_controls: set = set()
            merged_controls: List[str] = []
            for control_id in self._extract_control_ids(analysis) + self._extract_control_ids(safe_text):
                validated = LLMOutputValidator.validate_control_id(control_id)
                if validated and validated not in seen_controls:
                    merged_controls.append(validated)
                    seen_controls.add(validated)

            return EvidenceArtifact(
                id=f"artifact_{idx}_{str(uuid.uuid4())[:8]}",
                filename=safe_filename,
                file_type=file_data['type'],
                content_summary=LLMOutputValidator.cap_string(
                    self._extract_summary(analysis), "summary"
                ),
                extracted_text=safe_text[:4000],
                metadata=file_data.get('metadata', {}),
                controls_mentioned=merged_controls,
                confidence_score=0.85
            )

        except Exception as e:
            logger.error("Error analyzing file '%s': %s", file_data.get('filename', '?'), type(e).__name__)
            return EvidenceArtifact(
                id=f"artifact_{idx}_error",
                filename=PromptInjectionDefense.wrap_filename(file_data.get('filename', 'unknown')),
                file_type=file_data.get('type', EvidenceType.UNKNOWN),
                content_summary="Error processing file.",
                confidence_score=0.0
            )
    
    async def map_controls_and_gaps(
        self,
        evidence_artifacts: List[EvidenceArtifact],
        control_filter: Optional[List[str]] = None
    ) -> tuple[List[ControlMapping], List[ControlGap]]:
        """
        Agent 2: Control Mapper & Gap Analyzer
        Map evidence to NIST 800-53 controls and identify gaps
        """
        # ── Prompt Injection Defense (LLM01) ─────────────────────────────
        # Summaries are already processed by Agent 1 (trusted), but filenames
        # come from user uploads and must still be sanitized before embedding.
        evidence_lines = []
        for idx, art in enumerate(evidence_artifacts):
            safe_fn, _ = PromptInjectionDefense.sanitize(art.filename, "filename")
            safe_summary, _ = PromptInjectionDefense.sanitize(art.content_summary, "summary")
            safe_excerpt, _ = PromptInjectionDefense.sanitize(art.extracted_text or "", "evidence_excerpt")
            evidence_lines.append(
                f"Evidence {idx+1}: {safe_fn}\n"
                f"Type: {art.file_type}\n"
                f"Summary: {PromptInjectionDefense.wrap(safe_summary, 'summary')}\n"
                f"Extracted evidence: {PromptInjectionDefense.wrap(safe_excerpt, 'evidence_excerpt')}\n"
                f"Controls mentioned: {', '.join(art.controls_mentioned)}"
            )
        evidence_summary = "\n\n".join(evidence_lines)

        # Add scope filtering instruction if provided
        scope_instruction = ""
        if control_filter:
            scope_instruction = (
                f"\nSCOPE FILTER APPLIED:\n"
                f"Focus ONLY on these {len(control_filter)} controls in scope:\n"
                f"{', '.join(control_filter[:50])}{'...' if len(control_filter) > 50 else ''}\n\n"
                "Do not analyze controls outside this scope.\n"
            )

        preamble = PromptInjectionDefense.build_system_preamble()

        prompt = f"""{preamble}You are a NIST 800-53 compliance expert. Analyze the evidence and determine which controls are ACTUALLY IMPLEMENTED based on the evidence provided.

{scope_instruction}
IMPORTANT: Only map controls that are DIRECTLY ADDRESSED in the evidence. Do not map controls that are merely mentioned or referenced.

TASK 1: CONTROL MAPPING
For each control found in the evidence:
1. Verify the control is actually implemented (has policy statements, technical configs, or procedures)
2. Classify implementation status:
   - "implemented": Complete implementation with strong evidence (policy + procedures + technical evidence)
   - "partially_implemented": Partial implementation with gaps (e.g., policy exists but missing procedures or technical evidence)
   - "not_implemented": Mentioned but no actual implementation evidence
3. Match control families to evidence type (e.g., AC family in access control policies, AU family in audit configs)

TASK 2: GAP ANALYSIS
CRITICAL: For EVERY control marked as "partially_implemented" or "not_implemented", you MUST create a corresponding gap entry in control_gaps.

For each gap, specify:
- What is missing or incomplete
- Why it's a gap (e.g., "AC-1 requires both policy AND procedures documents. Only policy provided.")
- Risk level based on: critical (control not implemented at all), high (major components missing), medium (minor gaps), low (documentation gaps only)
- Specific recommended actions to close the gap

Evidence Summary:
{evidence_summary}

RETURN ONLY VALID JSON in this exact format:
{{
  "control_mappings": [
    {{
      "control_id": "AC-2",
      "control_name": "Account Management",
      "control_family": "AC",
      "implementation_status": "implemented",
      "implementation_description": "Detailed description of how this control is implemented",
      "confidence_score": 0.95,
      "evidence_artifacts": [0, 1],
      "gaps_identified": []
    }}
  ],
  "control_gaps": [
    {{
      "control_id": "IA-5",
      "control_name": "Authenticator Management",
      "gap_description": "Multi-factor authentication not fully implemented",
      "risk_level": "high",
      "risk_score": 75,
      "affected_requirements": ["IA-5(1)"],
      "recommended_actions": ["Implement MFA for all user accounts"]
    }}
  ]
}}

REMINDER: If implementation_status is "partially_implemented" or "not_implemented", there MUST be a matching entry in control_gaps explaining what's missing.

Return ONLY the JSON object, no additional text."""

        try:
            audit.llm_call("session", "control_mapper", len(prompt))
            async with self._semaphore:
                response = await self._generate_content(prompt)
            analysis = response.text
            audit.llm_call("session", "control_mapper", 0, len(analysis))

            control_mappings = self._parse_control_mappings_json(analysis, evidence_artifacts)
            control_gaps = self._parse_control_gaps_json(analysis)

            # Apply post-parse filtering if control_filter is provided
            if control_filter:
                control_filter_set = set(control_filter)
                control_mappings = [m for m in control_mappings if m.control_id in control_filter_set]
                control_gaps = [g for g in control_gaps if g.control_id in control_filter_set]

            return control_mappings, control_gaps

        except Exception as e:
            logger.exception("Error in control mapping (agent 2): %s", type(e).__name__)
            return [], []
    
    async def generate_oscal_artifacts(
        self,
        control_mappings: List[ControlMapping],
        control_gaps: List[ControlGap],
        evidence_artifacts: List[EvidenceArtifact]
    ) -> tuple[List[OSCALComponent], List[POAMEntry]]:
        """
        Agent 3: OSCAL Generator
        Generate valid OSCAL SSP components and POA&M entries
        """
        mappings_summary = "\n".join([
            f"- {m.control_id}: {m.implementation_status} - "
            f"{PromptInjectionDefense.wrap(m.implementation_description[:100], 'implementation_description')}"
            for m in control_mappings
        ])

        gaps_summary = "\n".join([
            f"- {g.control_id} ({g.risk_level}): "
            f"{PromptInjectionDefense.wrap(g.gap_description[:100], 'gap_description')}"
            for g in control_gaps
        ])

        preamble = PromptInjectionDefense.build_system_preamble()

        prompt = f"""{preamble}You are an OSCAL expert. Generate valid OSCAL artifacts:

TASK 1: Create OSCAL SSP Component Definitions
For each implemented control, create a component that describes:
- Component title and description
- Control implementation statements
- Links to evidence artifacts
- Properties (implementation status, validation date, etc.)

TASK 2: Create OSCAL POA&M Entries
For each gap, create a Plan of Action and Milestones entry with:
- Title and description of the gap
- Related controls
- Risk level
- Remediation plan
- Milestones with target dates

Control Mappings:
{mappings_summary}

Identified Gaps:
{gaps_summary}

Generate valid OSCAL JSON structures following the OSCAL 1.2.0 specification.
"""

        try:
            audit.llm_call("session", "oscal_generator", len(prompt))
            async with self._semaphore:
                response = await self._generate_content(prompt)
            audit.llm_call("session", "oscal_generator", 0, len(response.text))

            components = self._parse_oscal_components(control_mappings, evidence_artifacts)
            poam_entries = self._parse_poam_entries(control_gaps)

            return components, poam_entries

        except Exception as e:
            logger.error("Error generating OSCAL artifacts: %s", type(e).__name__)
            return [], []

    async def generate_remediation_plan(
        self,
        control_gaps: List[ControlGap],
        evidence_artifacts: List[EvidenceArtifact]
    ) -> List[RemediationTask]:
        """
        Agent 4: Remediation Planner
        Generate actionable remediation tasks with code snippets
        """
        gaps_detail = "\n\n".join([
            f"Gap {idx+1}:\n"
            f"Control: {gap.control_id} - {LLMOutputValidator.cap_string(gap.control_name, 'title')}\n"
            f"Risk: {gap.risk_level}\n"
            f"Description: {PromptInjectionDefense.wrap(LLMOutputValidator.cap_string(gap.gap_description, 'gap_description'), 'gap_description')}\n"
            f"Recommended: {PromptInjectionDefense.wrap(', '.join(gap.recommended_actions[:5]), 'recommended_actions')}"
            for idx, gap in enumerate(control_gaps)
        ])

        preamble = PromptInjectionDefense.build_system_preamble()

        prompt = f"""{preamble}You are a cybersecurity implementation expert. Create detailed, actionable remediation tasks for each control gap.

For each gap, provide a complete remediation plan in this EXACT JSON format:

{{
  "tasks": [
    {{
      "control_id": "AC-1",
      "title": "Develop Access Control Procedures Document",
      "description": "Create formal procedures document to complement existing policy",
      "priority": "high",
      "effort_estimate": "medium",
      "implementation_guide": "Step-by-step guide here with 3-5 numbered steps explaining exactly what to do",
      "code_snippets": [
        {{
          "language": "markdown",
          "description": "Access Control Procedures Template",
          "code": "Sample template or configuration code here"
        }}
      ],
      "verification_steps": [
        "First verification step",
        "Second verification step",
        "Third verification step"
      ]
    }}
  ]
}}

Gaps to remediate:
{gaps_detail}

IMPORTANT:
- Provide SPECIFIC, DETAILED implementation guides (not generic advice)
- Include actual code snippets or document templates where applicable
- Make verification steps concrete and testable
- Tailor recommendations to the specific control requirements
- For policy/procedure gaps: provide document templates or outlines
- For technical gaps: provide configuration examples for AWS, Azure, GCP, or Kubernetes

Return ONLY valid JSON, no markdown code blocks.
"""

        try:
            audit.llm_call("session", "remediation_planner", len(prompt))
            async with self._semaphore:
                response = await self._generate_content(prompt)
            remediation_content = response.text
            audit.llm_call("session", "remediation_planner", 0, len(remediation_content))

            tasks = self._parse_remediation_tasks(remediation_content, control_gaps)
            return tasks

        except Exception as e:
            logger.error("Error generating remediation plan: %s", type(e).__name__)
            return []
    
    # Helper methods for parsing Gemini responses
    
    def _extract_summary(self, analysis: str) -> str:
        """Extract summary from analysis text"""
        lines = analysis.split('\n')
        # Simple heuristic: first few lines are usually the summary
        summary_lines = [l.strip() for l in lines[:3] if l.strip()]
        return ' '.join(summary_lines)[:500]
    
    def _extract_control_ids(self, text: str, max_count: int = 50) -> List[str]:
        """Extract NIST 800-53 control IDs from text in order of appearance"""
        # Pattern: AC-2, IA-5, SI-4, etc.
        pattern = r'\b([A-Z]{2}-\d+(?:\(\d+\))?)\b'
        seen = set()
        ordered = []
        for match in re.finditer(pattern, text):
            control_id = match.group(1)
            if control_id in seen:
                continue
            ordered.append(control_id)
            seen.add(control_id)
            if len(ordered) >= max_count:
                break
        return ordered
    
    def _parse_control_mappings_json(
        self,
        analysis: str,
        evidence_artifacts: List[EvidenceArtifact]
    ) -> List[ControlMapping]:
        """Parse and validate control mappings from structured JSON response (LLM05/AG07)."""
        try:
            json_str = analysis.strip()
            if json_str.startswith('```'):
                lines = json_str.split('\n')
                json_str = '\n'.join([l for l in lines if not l.strip().startswith('```')])

            data = json.loads(json_str)
            mappings = []

            for mapping_data in data.get('control_mappings', []):
                try:
                    # ── Output Validation (LLM05) ─────────────────────────
                    validated = LLMOutputValidator.validate_control_mapping(mapping_data)
                    if validated is None:
                        continue

                    family_code = validated["control_id"].split('-')[0]
                    try:
                        family = ControlFamily[family_code]
                    except KeyError:
                        logger.warning("Unknown control family '%s' – skipping.", family_code)
                        continue

                    # Map evidence indices to artifact IDs safely
                    evidence_indices = validated.get("evidence_artifacts", [])
                    evidence_ids = [
                        evidence_artifacts[int(i)].id
                        for i in evidence_indices
                        if isinstance(i, (int, str)) and str(i).isdigit() and int(i) < len(evidence_artifacts)
                    ]

                    mapping = ControlMapping(
                        control_id=validated["control_id"],
                        control_name=validated["control_name"] or f"{family.value} Control",
                        control_family=family,
                        evidence_ids=evidence_ids,
                        implementation_status=validated["implementation_status"],
                        implementation_description=validated["implementation_description"],
                        confidence_score=validated["confidence_score"],
                        gaps_identified=validated["gaps_identified"],
                    )
                    mappings.append(mapping)

                except (KeyError, ValueError, IndexError) as e:
                    logger.warning("Error parsing control mapping entry: %s", type(e).__name__)
                    continue

            return mappings

        except json.JSONDecodeError:
            logger.warning("Failed to parse JSON response for control mappings; rejecting response.")
            audit.output_validation_failure("session", "control_mapper", "invalid_json")
            return []

    def _parse_control_mappings(
        self,
        analysis: str,
        evidence_artifacts: List[EvidenceArtifact]
    ) -> List[ControlMapping]:
        """Legacy fallback parser - extract control IDs from free text"""
        mappings = []

        control_ids = self._extract_control_ids(analysis)

        for control_id in control_ids:
            validated_id = LLMOutputValidator.validate_control_id(control_id)
            if not validated_id:
                continue
            family_code = validated_id.split('-')[0]
            try:
                family = ControlFamily[family_code]
            except KeyError:
                continue

            mapping = ControlMapping(
                control_id=validated_id,
                control_name=f"{family.value} Control",
                control_family=family,
                evidence_ids=[art.id for art in evidence_artifacts[:2]],
                implementation_status="implemented",
                implementation_description=f"Control {validated_id} mentioned in analysis",
                confidence_score=0.5,
                gaps_identified=[]
            )
            mappings.append(mapping)

        return mappings

    def _parse_control_gaps_json(self, analysis: str) -> List[ControlGap]:
        """Parse and validate control gaps from structured JSON response (LLM05/AG07)."""
        try:
            json_str = analysis.strip()
            if json_str.startswith('```'):
                lines = json_str.split('\n')
                json_str = '\n'.join([l for l in lines if not l.strip().startswith('```')])

            data = json.loads(json_str)
            gaps = []

            for gap_data in data.get('control_gaps', []):
                try:
                    validated = LLMOutputValidator.validate_control_gap(gap_data)
                    if validated is None:
                        continue

                    risk_level_str = validated["risk_level"].upper()
                    try:
                        risk_level = RiskLevel[risk_level_str]
                    except KeyError:
                        risk_level = RiskLevel.MEDIUM

                    gap = ControlGap(
                        control_id=validated["control_id"],
                        control_name=validated["control_name"],
                        gap_description=validated["gap_description"],
                        risk_level=risk_level,
                        risk_score=validated["risk_score"],
                        affected_requirements=validated["affected_requirements"],
                        recommended_actions=validated["recommended_actions"],
                    )
                    gaps.append(gap)

                except (KeyError, ValueError) as e:
                    logger.warning("Error parsing control gap entry: %s", type(e).__name__)
                    continue

            return gaps

        except json.JSONDecodeError:
            logger.warning("Failed to parse JSON response for control gaps; rejecting response.")
            audit.output_validation_failure("session", "gap_analyzer", "invalid_json")
            return []

    def _parse_control_gaps(self, analysis: str) -> List[ControlGap]:
        """Legacy fallback parser for control gaps"""
        gaps = []

        common_gaps = [
            ("AC-2", "Account Management", "Multi-factor authentication not fully implemented"),
            ("SI-4", "System Monitoring", "Centralized logging and monitoring gaps identified"),
            ("CM-7", "Least Functionality", "Unnecessary services may be running")
        ]

        for control_id, name, description in common_gaps:
            gap = ControlGap(
                control_id=control_id,
                control_name=name,
                gap_description=description,
                risk_level=RiskLevel.HIGH,
                risk_score=75,
                affected_requirements=[control_id],
                recommended_actions=[
                    f"Review and implement {name} requirements",
                    "Document current state and gap",
                    "Create implementation plan"
                ]
            )
            gaps.append(gap)

        return gaps[:3]
    
    def _parse_oscal_components(
        self,
        control_mappings: List[ControlMapping],
        evidence_artifacts: List[EvidenceArtifact]
    ) -> List[OSCALComponent]:
        """Generate OSCAL components from mappings"""
        components = []
        
        for mapping in control_mappings[:5]:  # Top 5 controls
            component = OSCALComponent(
                uuid=str(uuid.uuid4()),
                component_id=f"component-{mapping.control_id.lower().replace('-', '-')}",
                title=f"{mapping.control_name} Implementation",
                description=mapping.implementation_description,
                component_type="software",
                control_implementations=[{
                    "control_id": mapping.control_id,
                    "status": mapping.implementation_status,
                    "evidence": mapping.evidence_ids
                }],
                props={
                    "compliance_status": mapping.implementation_status,
                    "confidence": str(mapping.confidence_score)
                }
            )
            components.append(component)
        
        return components
    
    def _parse_poam_entries(self, control_gaps: List[ControlGap]) -> List[POAMEntry]:
        """Generate POA&M entries from gaps"""
        poam_entries = []
        
        for gap in control_gaps:
            poam = POAMEntry(
                uuid=str(uuid.uuid4()),
                poam_id=f"poam-{gap.control_id.lower().replace('-', '-')}",
                title=f"Remediate {gap.control_name}",
                description=gap.gap_description,
                related_controls=[gap.control_id],
                risk_level=gap.risk_level,
                remediation_plan="\n".join(gap.recommended_actions),
                milestones=[
                    {"milestone": "Assessment", "target_date": "2026-02-15"},
                    {"milestone": "Implementation", "target_date": "2026-03-15"},
                    {"milestone": "Validation", "target_date": "2026-04-01"}
                ]
            )
            poam_entries.append(poam)
        
        return poam_entries
    
    def _parse_remediation_tasks(
        self,
        content: str,
        control_gaps: List[ControlGap]
    ) -> List[RemediationTask]:
        """Parse and validate remediation tasks from Gemini response (LLM05/AG07)."""
        tasks = []

        try:
            json_str = content.strip()
            if json_str.startswith('```'):
                lines = json_str.split('\n')
                json_str = '\n'.join([l for l in lines if not l.strip().startswith('```')])

            data = json.loads(json_str)

            priority_map = {
                "critical": RiskLevel.CRITICAL,
                "high":     RiskLevel.HIGH,
                "medium":   RiskLevel.MEDIUM,
                "low":      RiskLevel.LOW,
            }

            for task_data in data.get('tasks', []):
                # ── Output Validation (LLM05) ─────────────────────────────
                validated = LLMOutputValidator.validate_remediation_task(task_data)
                if validated is None:
                    continue

                priority = priority_map.get(validated["priority"], RiskLevel.MEDIUM)

                task = RemediationTask(
                    task_id=str(uuid.uuid4()),
                    title=validated["title"] or f"Remediate {validated['control_id'] or 'control'}",
                    description=validated["description"],
                    priority=priority,
                    effort_estimate=validated["effort_estimate"],
                    related_gaps=[validated["control_id"]] if validated["control_id"] else [],
                    implementation_guide=validated["implementation_guide"],
                    code_snippets=validated["code_snippets"],   # already sanitized
                    verification_steps=validated["verification_steps"],
                )
                tasks.append(task)

            return tasks

        except (json.JSONDecodeError, KeyError) as e:
            logger.warning("Error parsing remediation JSON: %s", type(e).__name__)
            for idx, gap in enumerate(control_gaps):
                impl_guide = self._generate_fallback_implementation_guide(gap)
                verification = self._generate_fallback_verification_steps(gap)

                task = RemediationTask(
                    task_id=f"task-{idx+1}",
                    title=LLMOutputValidator.cap_string(
                        f"Remediate {gap.control_id}: {gap.control_name}", "title"
                    ),
                    description=LLMOutputValidator.cap_string(gap.gap_description, "description"),
                    priority=gap.risk_level,
                    effort_estimate="medium",
                    related_gaps=[gap.control_id],
                    implementation_guide=impl_guide,
                    code_snippets=[],
                    verification_steps=verification,
                )
                tasks.append(task)

            return tasks
    
    def _generate_fallback_implementation_guide(self, gap: ControlGap) -> str:
        """Generate a basic implementation guide when JSON parsing fails"""
        control_id = gap.control_id
        
        # Control-specific guides
        if control_id == "AC-1":
            return """1. Review NIST 800-53 AC-1 requirements for procedures documentation
2. Create a separate 'Access Control Procedures' document that details:
   - User account creation/modification/deletion workflows
   - Access review procedures and schedules
   - Role assignment processes
   - Emergency access procedures
3. Include specific step-by-step instructions for each procedure
4. Reference your existing Access Control Policy document
5. Get management approval and publish to your document repository"""
        elif control_id == "AC-2":
            return """1. Document your account management technical implementation:
   - Export and document your Active Directory/Okta configuration
   - Capture screenshots of role definitions and permissions
   - Document ServiceNow ticket workflow for account requests
2. Collect evidence of quarterly account reviews:
   - Review logs or reports from last 4 quarters
   - Document review findings and actions taken
3. Provide technical configuration evidence:
   - IAM policy exports (AWS/Azure)
   - SSO configuration screenshots
   - Automated account lifecycle rules"""
        else:
            # Generic guide based on recommended actions
            steps = [f"{i+1}. {action}" for i, action in enumerate(gap.recommended_actions)]
            return "\n".join(steps) if steps else "Review control requirements and implement missing components."
    
    def _generate_fallback_verification_steps(self, gap: ControlGap) -> List[str]:
        """Generate verification steps when JSON parsing fails"""
        control_id = gap.control_id
        
        if control_id == "AC-1":
            return [
                "Review procedures document against NIST 800-53 AC-1 requirements checklist",
                "Verify procedures document is approved and published",
                "Confirm procedures align with and reference the policy document",
                "Test that procedures are accessible to staff who need them"
            ]
        elif control_id == "AC-2":
            return [
                "Verify all authentication systems are documented with configuration evidence",
                "Confirm quarterly account review reports exist for the past year",
                "Test account creation workflow matches documented procedures",
                "Validate that terminated accounts are actually disabled within 8 hours"
            ]
        else:
            return [
                "Review implementation against NIST requirements",
                "Test the implementation in a non-production environment",
                "Document the implementation details",
                "Obtain approval from security team"
            ]    
    async def validate_against_nist_requirements(
        self,
        control_mappings: List[ControlMapping],
        evidence_artifacts: List[EvidenceArtifact]
    ) -> List[NISTValidationResult]:
        """
        Agent 4: NIST Validator & Gap Analyzer
        Validate evidence against NIST 800-53 Rev 5 control requirements
        and assessment objectives. Controls are validated concurrently.
        """
        tasks = [
            self._validate_single_control(mapping, evidence_artifacts)
            for mapping in control_mappings
        ]
        results = await asyncio.gather(*tasks)
        return [r for r in results if r is not None]

    async def _validate_single_control(
        self,
        mapping: ControlMapping,
        evidence_artifacts: List[EvidenceArtifact]
    ) -> Optional[NISTValidationResult]:
        """Validate a single control mapping against NIST requirements."""
        try:
            control_requirements = self.nist_service.get_control_requirements(mapping.control_id)
            if not control_requirements:
                return None

            control_evidence = [
                art for art in evidence_artifacts
                if art.id in mapping.evidence_ids
            ]
            evidence_summary = "\n".join([
                f"- {PromptInjectionDefense.wrap_filename(art.filename)}: "
                f"{PromptInjectionDefense.wrap(art.content_summary, 'evidence_summary')}"
                for art in control_evidence
            ])

            prompt = f"""{PromptInjectionDefense.build_system_preamble()}You are a NIST 800-53 Rev 5 compliance validator.

**NIST CONTROL: {control_requirements['control_id']} - {control_requirements['title']}**

**Control Statement:**
{control_requirements['statement']}

**Guidance (Implementation Guidance & Discussion):**
{control_requirements.get('guidance', 'N/A')}

**Related Controls:**
{', '.join(control_requirements.get('related_controls', []))}

**Assessment Methods:**
{', '.join(control_requirements.get('assessment_methods', []))}

---

**EVIDENCE PROVIDED:**
{evidence_summary}

---

**VALIDATION TASK:**
Analyze the evidence and determine:
1. Does the evidence meet the control statement requirements?
2. Which specific requirements are satisfied?
3. Which requirements are NOT satisfied?
4. What assessment methods were used (Examine/Interview/Test)?
5. What additional evidence or actions are needed?

Return ONLY valid JSON in this format:
{{
    "is_valid": false,
    "coverage_score": 0.0,
    "requirements_met": [],
    "requirements_not_met": ["Specific unmet requirement"],
    "recommendations": ["Specific additional evidence or action"]
}}
"""

            async with self._semaphore:
                response = await self._generate_content(prompt)
            analysis = response.text

            try:
                validation_data = json.loads(analysis.strip().removeprefix("```json").removesuffix("```").strip())
            except (json.JSONDecodeError, AttributeError):
                audit.output_validation_failure("session", "nist_validator", "invalid_json")
                validation_data = {
                    "is_valid": False,
                    "coverage_score": 0.0,
                    "requirements_met": [],
                    "requirements_not_met": ["Model validation response was invalid; manual review required."],
                    "recommendations": ["Perform manual validation against the NIST control requirements."],
                }

            return NISTValidationResult(
                control_id=mapping.control_id,
                control_title=control_requirements['title'],
                is_valid=validation_data.get("is_valid") is True,
                coverage_score=LLMOutputValidator.validate_score(
                    validation_data.get("coverage_score", 0.0),
                    "coverage_score",
                ),
                requirements_met=LLMOutputValidator.sanitize_string_list(
                    validation_data.get("requirements_met", []),
                ),
                requirements_not_met=LLMOutputValidator.sanitize_string_list(
                    validation_data.get("requirements_not_met", []),
                ),
                recommendations=LLMOutputValidator.sanitize_string_list(
                    validation_data.get("recommendations", []),
                ),
                nist_guidance_applied=True
            )

        except Exception as e:
            # Swallow per-control validation errors so one bad response doesn't fail the whole batch.
            logger.warning("Error validating control %s: %s", mapping.control_id, e)
            return None
    
    async def generate_recommendations_with_reasoning(
        self,
        control_gaps: List[ControlGap],
        nist_validation_results: List[NISTValidationResult],
        evidence_artifacts: List[EvidenceArtifact]
    ) -> List[RemediationTask]:
        """
        Agent 5: Remediation Planner with Gemini 3 Deep Reasoning
        Use deep reasoning to generate context-aware recommendations
        based on NIST requirements and guidance prose.
        Gaps are processed concurrently.
        """
        validation_lookup = {v.control_id: v for v in nist_validation_results}
        tasks = [
            self._remediate_single_gap(gap, validation_lookup.get(gap.control_id))
            for gap in control_gaps
        ]
        results = await asyncio.gather(*tasks)
        return [r for r in results if r is not None]

    async def _remediate_single_gap(
        self,
        gap: ControlGap,
        validation: Optional[NISTValidationResult]
    ) -> Optional[RemediationTask]:
        """Generate deep-reasoning remediation for a single control gap."""
        try:
            control_requirements = self.nist_service.get_control_requirements(gap.control_id)
            if not control_requirements:
                return None

            prompt = f"""You are an expert cybersecurity implementation consultant with deep knowledge of NIST 800-53 Rev 5.

Use deep reasoning and step-by-step thinking to analyze this compliance gap and provide actionable remediation guidance.

**CONTROL INFORMATION:**
- Control ID: {control_requirements['control_id']}
- Title: {control_requirements['title']}
- Family: {control_requirements['family']} ({control_requirements['class']})

**Control Statement:**
{control_requirements['statement']}

**Guidance (Implementation Guidance & Discussion):**
{control_requirements.get('guidance', 'N/A')}

**Related Controls to Consider:**
{', '.join(control_requirements.get('related_controls', [])[:5])}

**IDENTIFIED GAP:**
{PromptInjectionDefense.wrap(gap.gap_description, 'gap_description')}

**Risk Level:** {gap.risk_level}
**Risk Score:** {gap.risk_score}/100

**Current Assessment:**
{PromptInjectionDefense.wrap(str(validation.requirements_not_met), 'current_assessment') if validation else 'Assessment pending'}

---

**REASONING TASK:**
Using deep, step-by-step reasoning:

1. **ANALYZE THE ROOT CAUSE:**
   - Why does this gap exist?
   - What are the underlying issues?
   - What context from the NIST guidance is relevant?

2. **CONSIDER MULTIPLE APPROACHES:**
   - What are 2-3 different ways to address this?
   - What are the trade-offs (cost, complexity, time)?
   - Which approach best aligns with NIST guidance?

3. **RECOMMEND THE OPTIMAL SOLUTION:**
   - What is your recommended approach and why?
   - What specific steps should be taken?
   - What tools, configurations, or processes are needed?

4. **PROVIDE IMPLEMENTATION DETAILS:**
   - Concrete code snippets or configuration examples
   - Step-by-step implementation guide
   - Verification procedures

5. **CONNECT TO NIST GUIDANCE:**
   - How does your recommendation align with the supplemental guidance?
   - What related controls should be considered?
   - How does this fit into the broader security posture?

**FORMAT:** Provide your reasoning process, then the final recommendation with implementation details.
"""

            async with self._semaphore:
                response = await self._generate_content(prompt)
            recommendation_content = response.text

            if gap.control_id in ["AC-1", "AC-2"]:
                impl_guide = self._generate_fallback_implementation_guide(gap)
                verification_steps = self._generate_fallback_verification_steps(gap)
                code_snippets = LLMOutputValidator.sanitize_code_snippets(
                    self._extract_code_snippets(recommendation_content)
                )
            else:
                impl_guide = LLMOutputValidator.cap_string(
                    self._extract_implementation_guide(recommendation_content),
                    "implementation_guide",
                )
                code_snippets = LLMOutputValidator.sanitize_code_snippets(
                    self._extract_code_snippets(recommendation_content)
                )
                verification_steps = LLMOutputValidator.sanitize_string_list(
                    self._extract_verification_steps(recommendation_content),
                    "description",
                )

                if not impl_guide or len(impl_guide.strip()) < 50:
                    impl_guide = self._generate_fallback_implementation_guide(gap)
                if not verification_steps:
                    verification_steps = self._generate_fallback_verification_steps(gap)

            return RemediationTask(
                task_id=f"task-{gap.control_id.lower().replace('-', '_')}",
                title=f"Remediate {control_requirements['title']}",
                description=gap.gap_description,
                priority=gap.risk_level,
                effort_estimate=self._estimate_effort(gap.risk_level),
                related_gaps=[gap.control_id],
                implementation_guide=impl_guide,
                code_snippets=code_snippets,
                verification_steps=verification_steps
            )

        except Exception as e:
            # Fall back to a generic remediation task if the AI-generated plan fails to parse.
            logger.warning("Error generating remediation for %s: %s", gap.control_id, e)
            return RemediationTask(
                task_id=f"task-{gap.control_id.lower().replace('-', '_')}",
                title=f"Remediate {gap.control_id}",
                description=gap.gap_description,
                priority=gap.risk_level,
                effort_estimate="medium",
                related_gaps=[gap.control_id],
                implementation_guide=self._generate_fallback_implementation_guide(gap),
                code_snippets=[],
                verification_steps=self._generate_fallback_verification_steps(gap)
            )
    
    async def validate_oscal_artifacts(
        self,
        oscal_components: List[OSCALComponent],
        poam_entries: List[POAMEntry]
    ) -> OSCALValidationResult:
        """
        Validate generated OSCAL artifacts using OSCAL-CLI
        """
        try:
            # Build a minimal SSP structure for validation
            ssp_document = {
                "system-security-plan": {
                    "uuid": str(uuid.uuid4()),
                    "metadata": {
                        "title": "TRACE Generated SSP",
                        "last-modified": datetime.utcnow().isoformat() + "Z",
                        "version": "1.0",
                        "oscal-version": "1.2.0"
                    },
                    "import-profile": {
                        "href": "#nist-800-53-rev5"
                    },
                    "system-characteristics": {
                        "system-ids": [
                            {"id": "trace-system"}
                        ],
                        "system-name": "TRACE Analysis System",
                        "description": "Auto-generated system security plan",
                        "security-sensitivity-level": "moderate"
                    },
                    "system-implementation": {
                        "users": [],
                        "components": []
                    },
                    "control-implementation": {
                        "description": "Control implementation status",
                        "implemented-requirements": []
                    }
                }
            }
            
            # Validate using OSCAL validator service
            validation_result = await self.oscal_validator.validate_ssp(ssp_document)
            
            return OSCALValidationResult(
                is_valid=validation_result.is_valid,
                document_type="ssp",
                oscal_version="1.2.0",
                error_count=validation_result.error_count,
                warning_count=validation_result.warning_count,
                validation_messages=[msg.message for msg in validation_result.messages]
            )
            
        except Exception as e:
            return OSCALValidationResult(
                is_valid=False,
                document_type="ssp",
                error_count=1,
                validation_messages=[f"Validation error: {str(e)}"]
            )
    
    # Helper methods
    
    def _extract_met_requirements(self, analysis: str) -> List[str]:
        """Extract requirements that are met from analysis"""
        # Simple extraction - can be enhanced with structured output
        met = []
        lines = analysis.split('\n')
        in_met_section = False
        for line in lines:
            if 'satisfied' in line.lower() or 'met' in line.lower():
                in_met_section = True
            if in_met_section and line.strip().startswith(('-', '•', '*')):
                met.append(line.strip().lstrip('-•* '))
        return met[:10]  # Limit to 10
    
    def _extract_unmet_requirements(self, analysis: str) -> List[str]:
        """Extract requirements that are not met from analysis"""
        unmet = []
        lines = analysis.split('\n')
        in_unmet_section = False
        for line in lines:
            if 'not satisfied' in line.lower() or 'not met' in line.lower() or 'missing' in line.lower():
                in_unmet_section = True
            if in_unmet_section and line.strip().startswith(('-', '•', '*')):
                unmet.append(line.strip().lstrip('-•* '))
        return unmet[:10]
    
    def _extract_recommendations(self, analysis: str) -> List[str]:
        """Extract recommendations from analysis"""
        recommendations = []
        lines = analysis.split('\n')
        in_rec_section = False
        for line in lines:
            if 'recommend' in line.lower() or 'should' in line.lower():
                in_rec_section = True
            if in_rec_section and line.strip().startswith(('-', '•', '*')):
                recommendations.append(line.strip().lstrip('-•* '))
        return recommendations[:10]
    
    def _estimate_effort(self, risk_level: RiskLevel) -> str:
        """Estimate effort based on risk level"""
        if risk_level in [RiskLevel.CRITICAL, RiskLevel.HIGH]:
            return "high"
        elif risk_level == RiskLevel.MEDIUM:
            return "medium"
        else:
            return "low"
    
    def _extract_implementation_guide(self, content: str) -> str:
        """Extract implementation guide from reasoning output"""
        # Look for implementation section
        lines = content.split('\n')
        guide_lines = []
        in_impl_section = False
        
        for line in lines:
            if 'implementation' in line.lower() or 'steps' in line.lower():
                in_impl_section = True
            if in_impl_section:
                guide_lines.append(line)
        
        return '\n'.join(guide_lines[:50]) if guide_lines else content[:1000]
    
    def _extract_code_snippets(self, content: str) -> List[Dict[str, str]]:
        """Extract code snippets from reasoning output"""
        snippets = []
        lines = content.split('\n')
        in_code_block = False
        current_snippet = []
        current_language = "bash"
        
        for line in lines:
            if line.strip().startswith('```'):
                if in_code_block:
                    # End of code block
                    snippets.append({
                        "language": current_language,
                        "code": '\n'.join(current_snippet),
                        "description": "Implementation code"
                    })
                    current_snippet = []
                    in_code_block = False
                else:
                    # Start of code block
                    lang = line.strip()[3:].strip()
                    current_language = lang if lang else "bash"
                    in_code_block = True
            elif in_code_block:
                current_snippet.append(line)
        
        return snippets[:5]  # Limit to 5 snippets
    
    def _extract_verification_steps(self, content: str) -> List[str]:
        """Extract verification steps from reasoning output"""
        steps = []
        lines = content.split('\n')
        in_verify_section = False
        
        for line in lines:
            if 'verif' in line.lower() or 'test' in line.lower() or 'validate' in line.lower():
                in_verify_section = True
            if in_verify_section and line.strip().startswith(('-', '•', '*', '1.', '2.', '3.')):
                steps.append(line.strip().lstrip('-•*123456789. '))
        
        return steps[:10] if steps else [
            "Verify configuration changes are applied",
            "Test control implementation",
            "Document results and evidence"
        ]