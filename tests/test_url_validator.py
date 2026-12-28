"""Tests for LinkedIn URL normalization and validation."""

from aural.discovery.url_validator import normalize_linkedin_url, validate_linkedin_url


def test_normalize_valid_urls():
    assert (
        normalize_linkedin_url("https://www.linkedin.com/in/ada-lovelace/?trk=public_profile")
        == "https://www.linkedin.com/in/ada-lovelace"
    )
    assert (
        normalize_linkedin_url("http://in.linkedin.com/in/alan-turing-123/")
        == "https://www.linkedin.com/in/alan-turing-123"
    )
    assert (
        normalize_linkedin_url("linkedin.com/in/grace-hopper")
        == "https://www.linkedin.com/in/grace-hopper"
    )


def test_reject_non_profile_urls():
    assert normalize_linkedin_url("https://www.linkedin.com/company/openai") is None
    assert normalize_linkedin_url("https://www.linkedin.com/pub/dir/Ada/Lovelace") is None
    assert normalize_linkedin_url("https://www.linkedin.com/jobs/view/12345") is None
    assert normalize_linkedin_url("https://example.com/in/ada-lovelace") is None
    assert normalize_linkedin_url("https://www.linkedin.com/in/") is None


def test_validate_linkedin_url_format():
    res = validate_linkedin_url("https://uk.linkedin.com/in/charles-babbage?foo=bar")
    assert res.is_valid is True
    assert res.normalized_url == "https://www.linkedin.com/in/charles-babbage"

    bad = validate_linkedin_url("https://www.linkedin.com/company/babbage-inc")
    assert bad.is_valid is False
    assert bad.normalized_url == ""
