def test_research_api_only_exposes_used_parameters():
    import inspect

    from metis_lite import research

    assert "bank" not in inspect.signature(research.schema_for).parameters
    assert "bank" not in inspect.signature(research.system_prompt).parameters
    assert "cache_dir" not in inspect.signature(research.repair).parameters
