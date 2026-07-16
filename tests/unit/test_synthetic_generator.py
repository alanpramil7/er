from tools.synthetic.generator import SyntheticGenerator, load_profiles


def test_tiny_and_ci_profiles_are_deterministic_and_versioned() -> None:
    profiles = load_profiles("tools/synthetic/profiles.yaml")
    generator = SyntheticGenerator(seed=7716)

    first = generator.generate(profiles["tiny"])
    second = generator.generate(profiles["tiny"])

    assert first == second
    assert len(first.source_records) == profiles["tiny"].source_record_count
    assert profiles["ci"].source_record_count > profiles["tiny"].source_record_count
    assert first.generator_version == "synthetic-v1"


def test_oracle_contains_required_resolution_edge_cases() -> None:
    profiles = load_profiles("tools/synthetic/profiles.yaml")
    corpus = SyntheticGenerator(seed=7716).generate(profiles["tiny"])
    case_types = {case.case_type for case in corpus.oracle_cases}

    assert {
        "hard_negative",
        "multilingual_transliteration",
        "conflicting_identifiers",
        "shared_domain",
        "shared_address",
        "parent_subsidiary",
        "sparse_record",
        "cross_residency",
    } <= case_types
