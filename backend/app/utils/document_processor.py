"""
Extracts text/metadata from uploaded evidence files (PDF, DOCX, images,
JSON/YAML configs, and plain text) so it can be handed to GeminiService for
analysis. Includes input-hardening guards (size caps, YAML-bomb / zip-bomb
protection) since these files come directly from untrusted users.
"""
import io
import PyPDF2
import pdfplumber
from docx import Document
from PIL import Image
import yaml
import json
import logging
import zipfile
from typing import Dict, Any, Optional
from pathlib import Path

from app.models import EvidenceType

logger = logging.getLogger("trace.document_processor")

# ---------------------------------------------------------------------------
# Input hardening constants (AG03 / LLM04)
# ---------------------------------------------------------------------------

# Maximum characters extracted from any document.  Prevents memory exhaustion
# from extremely large files that pass the size check but contain dense text.
_MAX_EXTRACTED_CHARS = 200_000  # ~200 KB of text

# Maximum YAML/JSON nesting depth to guard against "billion laughs" / YAML bombs.
_MAX_YAML_DEPTH = 10

# Maximum number of top-level keys in a parsed config to prevent enumeration attacks.
_MAX_CONFIG_KEYS = 500

_MAX_DOCX_ENTRIES = 10_000
_MAX_DOCX_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
_MAX_DOCX_COMPRESSION_RATIO = 100
_MAX_IMAGE_PIXELS = 25_000_000


def _check_yaml_depth(obj: Any, depth: int = 0) -> None:
    """
    Raise ValueError if the YAML object exceeds the maximum nesting depth.
    Protects against deeply nested YAML bombs.
    """
    if depth > _MAX_YAML_DEPTH:
        raise ValueError(f"YAML/JSON nesting depth exceeds maximum allowed ({_MAX_YAML_DEPTH}).")
    if isinstance(obj, dict):
        for v in obj.values():
            _check_yaml_depth(v, depth + 1)
    elif isinstance(obj, list):
        for item in obj:
            _check_yaml_depth(item, depth + 1)


class DocumentProcessor:
    """Process various document types and extract content"""
    
    @staticmethod
    def process_pdf(file_content: bytes, filename: str) -> Dict[str, Any]:
        """Extract text and metadata from PDF files"""
        try:
            with pdfplumber.open(io.BytesIO(file_content)) as pdf:
                text = ""
                tables = []

                for page in pdf.pages:
                    page_text = page.extract_text()
                    if page_text:
                        text += page_text + "\n\n"
                        # ── Input hardening: cap extracted text (AG03) ────
                        if len(text) >= _MAX_EXTRACTED_CHARS:
                            text = text[:_MAX_EXTRACTED_CHARS]
                            logger.warning("PDF '%s' text truncated at %d chars.", filename, _MAX_EXTRACTED_CHARS)
                            break

                    page_tables = page.extract_tables()
                    if page_tables:
                        tables.extend(page_tables)

                metadata = {
                    "num_pages":  len(pdf.pages),
                    "has_tables": len(tables) > 0,
                    "table_count": len(tables),
                }

                return {
                    "text":     text.strip(),
                    "metadata": metadata,
                    "tables":   tables,
                    "type":     EvidenceType.PDF_DOCUMENT,
                }
        except Exception:
            # pdfplumber failed (e.g. malformed/encrypted PDF) — fall back to PyPDF2's
            # simpler extractor before giving up entirely.
            try:
                pdf_reader = PyPDF2.PdfReader(io.BytesIO(file_content))
                text = ""
                for page in pdf_reader.pages:
                    text += page.extract_text() + "\n\n"
                    if len(text) >= _MAX_EXTRACTED_CHARS:
                        text = text[:_MAX_EXTRACTED_CHARS]
                        break

                return {
                    "text":     text.strip(),
                    "metadata": {"num_pages": len(pdf_reader.pages)},
                    "tables":   [],
                    "type":     EvidenceType.PDF_DOCUMENT,
                }
            except Exception as fallback_error:
                raise Exception(f"PDF processing failed: {type(fallback_error).__name__}")
    
    @staticmethod
    def process_docx(file_content: bytes, filename: str) -> Dict[str, Any]:
        """Extract text from Word documents"""
        try:
            with zipfile.ZipFile(io.BytesIO(file_content)) as archive:
                entries = archive.infolist()
                if len(entries) > _MAX_DOCX_ENTRIES:
                    raise ValueError("DOCX archive contains too many entries")
                total_uncompressed = sum(entry.file_size for entry in entries)
                if total_uncompressed > _MAX_DOCX_UNCOMPRESSED_BYTES:
                    raise ValueError("DOCX archive expands beyond the allowed size")
                for entry in entries:
                    if entry.compress_size == 0:
                        continue
                    if entry.file_size / entry.compress_size > _MAX_DOCX_COMPRESSION_RATIO:
                        raise ValueError("DOCX archive has a suspicious compression ratio")

            doc = Document(io.BytesIO(file_content))
            
            # Extract text from paragraphs
            text = "\n\n".join([para.text for para in doc.paragraphs if para.text.strip()])
            
            # Extract text from tables
            table_text = []
            for table in doc.tables:
                for row in table.rows:
                    row_text = " | ".join([cell.text for cell in row.cells])
                    table_text.append(row_text)

            combined_text = "\n".join([text, *table_text])[:_MAX_EXTRACTED_CHARS]
            
            metadata = {
                "num_paragraphs": len(doc.paragraphs),
                "num_tables": len(doc.tables),
                "num_sections": len(doc.sections)
            }
            
            return {
                "text": combined_text,
                "metadata": metadata,
                "tables": table_text,
                "type": EvidenceType.WORD_DOCUMENT
            }
        except Exception as e:
            raise Exception(f"DOCX processing failed: {str(e)}")
    
    @staticmethod
    def process_image(file_content: bytes, filename: str) -> Dict[str, Any]:
        """Process image files (screenshots, diagrams)"""
        try:
            image = Image.open(io.BytesIO(file_content))
            
            # Detect if it's likely a diagram or screenshot
            width, height = image.size
            if width * height > _MAX_IMAGE_PIXELS:
                raise ValueError("Image dimensions exceed the allowed pixel count")
            image.verify()
            is_diagram = any(keyword in filename.lower() 
                           for keyword in ["diagram", "architecture", "network", "topology"])
            
            metadata = {
                "width": width,
                "height": height,
                "format": image.format,
                "mode": image.mode,
                "is_diagram": is_diagram
            }
            
            evidence_type = EvidenceType.NETWORK_DIAGRAM if is_diagram else EvidenceType.SCREENSHOT
            
            # Convert to base64 for Gemini multimodal input (done by caller)
            return {
                "text": None,  # Will be extracted by Gemini vision
                "metadata": metadata,
                "image_data": file_content,
                "type": evidence_type
            }
        except Exception as e:
            raise Exception(f"Image processing failed: {str(e)}")
    
    @staticmethod
    def process_config_file(file_content: bytes, filename: str) -> Dict[str, Any]:
        """Process configuration files (JSON, YAML, etc.)"""
        try:
            content_str = file_content.decode('utf-8')

            # ── Input hardening: cap text size (AG03) ────────────────────
            if len(content_str) > _MAX_EXTRACTED_CHARS:
                content_str = content_str[:_MAX_EXTRACTED_CHARS]
                logger.warning("Config file '%s' text truncated at %d chars.", filename, _MAX_EXTRACTED_CHARS)

            parsed_data = None
            file_format = None

            if filename.endswith('.json'):
                try:
                    parsed_data = json.loads(content_str)
                    _check_yaml_depth(parsed_data)   # reuse depth checker
                except (json.JSONDecodeError, ValueError) as e:
                    raise Exception(f"JSON parsing failed: {type(e).__name__}")
                file_format = "json"
            elif filename.endswith(('.yaml', '.yml')):
                try:
                    # yaml.safe_load already disables arbitrary code execution;
                    # depth check guards against deeply nested YAML bombs.
                    parsed_data = yaml.safe_load(content_str)
                    if parsed_data is not None:
                        _check_yaml_depth(parsed_data)
                except (yaml.YAMLError, ValueError) as e:
                    raise Exception(f"YAML parsing failed: {type(e).__name__}")
                file_format = "yaml"
            else:
                file_format = "text"

            return {
                "text":     content_str,
                "metadata": {
                    "format":     file_format,
                    "line_count": len(content_str.split('\n')),
                },
                "parsed_data": parsed_data,
                "type":        EvidenceType.CONFIG_FILE,
            }
        except Exception as e:
            raise Exception(f"Config file processing failed: {type(e).__name__}")
    
    @staticmethod
    def detect_file_type(filename: str, content_type: str) -> EvidenceType:
        """Detect the type of evidence file"""
        filename_lower = filename.lower()
        
        if content_type == "application/pdf" or filename_lower.endswith('.pdf'):
            return EvidenceType.PDF_DOCUMENT
        elif filename_lower.endswith('.docx'):
            return EvidenceType.WORD_DOCUMENT
        elif content_type.startswith('image/'):
            if any(keyword in filename_lower for keyword in ["diagram", "architecture", "network"]):
                return EvidenceType.NETWORK_DIAGRAM
            return EvidenceType.SCREENSHOT
        elif filename_lower.endswith(('.json', '.yaml', '.yml', '.tf', '.hcl')):
            return EvidenceType.CONFIG_FILE
        elif any(keyword in filename_lower for keyword in ["policy", "procedure", "standard"]):
            return EvidenceType.POLICY_DOCUMENT
        else:
            return EvidenceType.UNKNOWN
    
    @staticmethod
    def process_file(file_content: bytes, filename: str, content_type: str) -> Dict[str, Any]:
        """Main entry point to process any file type"""
        file_type = DocumentProcessor.detect_file_type(filename, content_type)
        
        if file_type == EvidenceType.PDF_DOCUMENT:
            return DocumentProcessor.process_pdf(file_content, filename)
        elif file_type == EvidenceType.WORD_DOCUMENT:
            return DocumentProcessor.process_docx(file_content, filename)
        elif file_type in [EvidenceType.SCREENSHOT, EvidenceType.NETWORK_DIAGRAM]:
            return DocumentProcessor.process_image(file_content, filename)
        elif file_type == EvidenceType.CONFIG_FILE:
            return DocumentProcessor.process_config_file(file_content, filename)
        else:
            # Try to read as text
            try:
                text = file_content.decode('utf-8')
                # Cap extracted text (AG03)
                if len(text) > _MAX_EXTRACTED_CHARS:
                    text = text[:_MAX_EXTRACTED_CHARS]
                return {
                    "text":     text,
                    "metadata": {},
                    "type":     EvidenceType.UNKNOWN,
                }
            except Exception:
                raise Exception(f"Unsupported file type: {filename}")
