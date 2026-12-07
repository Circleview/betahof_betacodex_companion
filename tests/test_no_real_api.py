"""Idee dce2e57f: Tests dürfen nie die echte Anthropic-API erreichen."""
import pytest

from app import extraction, image_review, llm, source_discovery, summarization


@pytest.mark.parametrize(
    "module,name",
    [(llm, "_get_client"), (source_discovery, "_get_client"), (summarization, "_get_client"),
     (image_review, "_get_client"), (extraction, "_get_anthropic_client")],
)
def test_real_client_getters_raise_in_tests(module, name):
    with pytest.raises(RuntimeError, match="echte API"):
        getattr(module, name)()
