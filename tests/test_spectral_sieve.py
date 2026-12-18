import pytest

from spectral_sieve import (
    phase_comb_filter,
    render_phase_comb,
    roots_of_unity_delta,
    spectral_sieve,
    spectral_sieve_primes,
    spectral_survives,
    verify_cos_zero_identity,
)


def test_phase_comb_filter_matches_divisibility_exactly():
    assert [phase_comb_filter(n, 5) for n in range(10)] == [
        1, 0, 0, 0, 0, 1, 0, 0, 0, 0,
    ]
    assert phase_comb_filter(-12, 3) == 1
    assert phase_comb_filter(-11, 3) == 0


def test_spectral_sieve_handles_small_limits():
    assert spectral_sieve(-10) == []
    assert spectral_sieve(0) == []
    assert spectral_sieve(1) == []
    assert spectral_sieve(2) == [2]
    assert spectral_sieve(3) == [2, 3]


def test_spectral_sieve_returns_primes_through_limit():
    assert spectral_sieve(30) == [2, 3, 5, 7, 11, 13, 17, 19, 23, 29]
    primes = spectral_sieve(10_000)
    assert len(primes) == 1_229
    assert primes[-1] == 9_973


@pytest.mark.parametrize("value", [2.5, "10", True])
def test_spectral_sieve_rejects_non_integer_limits(value):
    with pytest.raises(TypeError, match="limit must be an integer"):
        spectral_sieve(value)


def test_phase_comb_filter_validates_arguments():
    with pytest.raises(ValueError, match="at least 2"):
        phase_comb_filter(10, 1)
    with pytest.raises(TypeError, match="n must be an integer"):
        phase_comb_filter(1.5, 2)
    with pytest.raises(TypeError, match="modulus must be an integer"):
        phase_comb_filter(10, 2.5)


def test_roots_of_unity_delta_exposes_divisibility_filter():
    assert roots_of_unity_delta(5, 10) == pytest.approx(1.0)
    assert roots_of_unity_delta(5, 11) == pytest.approx(0.0, abs=1e-12)
    with pytest.raises(ValueError, match="positive integer"):
        roots_of_unity_delta(0, 10)


def test_cos_zero_report_is_explicit_about_its_inputs():
    report = verify_cos_zero_identity((1.0, 2.0))
    assert report.valid
    assert report.cos_zero == 1.0
    assert report.phi_zero == 1.5
    assert report.zero_count == 2
    assert "cos(0) = 1.0" in report.formatted_report

    with pytest.raises(ValueError, match="finite positive"):
        verify_cos_zero_identity((0.0,))


def test_bitset_result_and_individual_survivors_agree():
    result = spectral_sieve_primes(30)
    assert result.primes == spectral_sieve(30)
    assert result.prime_count == 10
    assert result.base_primes_used == [2, 3, 5]
    assert result.bitset_bytes == 4
    assert result.workspace_bytes == 14
    assert [n for n in range(2, 31) if spectral_survives(n, 30)] == result.primes
    assert spectral_survives(1, 30) == 0
    assert spectral_survives(31, 30) == 0


def test_segmented_sieve_crosses_segment_boundaries():
    result = spectral_sieve_primes(100_000)
    assert result.prime_count == 9_592
    assert result.primes[-1] == 99_991
    assert result.workspace_bytes <= 1 << 15


def test_sieve_result_validates_negative_limit_and_empty_ranges():
    assert spectral_sieve_primes(1).bitset_bytes == 0
    with pytest.raises(ValueError, match="non-negative"):
        spectral_sieve_primes(-1)


def test_phase_comb_rendering_shows_marks_and_validates_columns():
    diagram = render_phase_comb(10, columns=5)
    assert "Phase-comb sieve through 10" in diagram
    assert "p=2" in diagram
    assert "prime" in diagram
    assert "*" in diagram
    with pytest.raises(ValueError, match="at least 1"):
        render_phase_comb(10, columns=0)


def test_report_matches_supplied_limit_100_sample():
    identity = verify_cos_zero_identity()
    result = spectral_sieve_primes(100)

    assert identity.valid
    assert identity.phi_zero == pytest.approx(0.602113, abs=1e-6)
    assert result.prime_count == 25
    assert result.bitset_bytes == 13
    assert result.primes[:10] == [2, 3, 5, 7, 11, 13, 17, 19, 23, 29]
    assert spectral_survives(97, 100) == 1
    assert spectral_survives(49, 100) == 0
    with pytest.raises(ValueError, match="non-negative"):
        spectral_survives(2, -1)