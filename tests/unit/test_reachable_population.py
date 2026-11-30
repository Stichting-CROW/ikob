import numpy as np
import pytest

from ikob import utils


@pytest.fixture(
    params=[
        np.array([[0.8, 0.15, 0.05], [0.2, 0.7, 0.1], [0.1, 0.2, 0.5]]),
        np.eye(3) * 0.8,
    ],
    ids=["complicated_matrix", "diagonal_matrix"],
)
def reachable_population_setup(request, segs_capture):
    """Common setup for reachable population tests.

    The setup regards reachable working population by employers"""
    import ikob.reachable_population as rp

    pod = "Restdag"
    motive = "werk or something else"
    regime = "Basis"

    # Job counts should not matter for total potential companies (citizens reaching destinations).
    jobs_income = np.array(
        [
            [100.0, 0.0, 0.0, 40.0],
            [100.0, 0.0, 0.0, 20.0],
            [80.0, 0.0, 0.0, 30.0],
        ]
    )

    # All zones have the same working population for low income.
    working_pop_income = np.array(
        [
            [50.0, 50.0, 0, 100.0],
            [100.0, 100.0, 0, 200.0],
            [75.0, 75.0, 0, 150.0],
        ]
    )

    # Distribution matrix for target group: 3 zones × 60 columns.
    # Total results should not be dependent on this distribution.
    distribution_per_income = np.zeros((3, 15), dtype=float)
    distribution_per_income[0, 0] = 1.0
    distribution_per_income[1, 0] = 0.5
    distribution_per_income[1, 1] = 0.5
    distribution_per_income[2, 0] = 0.3
    distribution_per_income[2, 1] = 0.4
    distribution_per_income[2, 2] = 0.3

    distribution = np.zeros((3, 60), dtype=float)
    distribution[:, 0:15] = distribution_per_income * (1 / 4)
    distribution[:, 15:30] = distribution_per_income * (1 / 4)
    distribution[:, 45:60] = distribution_per_income * (1 / 2)

    segs_capture(
        {
            ("Beroepsbevolking_inkomensklasse", "2023"): working_pop_income,
            ("Arbeidsplaatsen_inkomensklasse", "2023"): jobs_income,
            ("Verdeling_over_groepen", "2023"): distribution,
        }
    )

    class _Weights:
        def get(self, _key):
            return request.param

    config = {
        "__filename__": "pytest",
        "project": {
            "verstedelijkingsscenario": "2023",
            "beprijzingsregime": regime,
            "motief": {
                "naam": motive,
                "reizende populatie": "path/to/Beroepsbevolking_inkomensklasse",
                "bestemmingsplaatsen": "path/to/Arbeidsplaatsen_inkomensklasse",
            },
            "welke_inkomensgroepen": utils.INCOME_GROUPS,
            "paden": {
                "output_directory": "out",
                "skims_directory": "skims",
                "segs_directory": "segs",
            },
        },
        "skims": {"dagsoort": [pod]},
        "verdeling": {"Percelektrisch": {"laag": 0.0, "middellaag": 0.0, "middelhoog": 0.0, "hoog": 0.0}},
        "geavanceerd": {"welke_groepen": ["alle groepen"]},
    }

    reachable_populations = rp.calculate_reachable_population(config, _Weights(), _Weights())  # type: ignore

    return {
        "config": config,
        "weights": _Weights(),
        "reachable_populations": reachable_populations,
        "pod": pod,
        "motive": motive,
        "working_pop_income": working_pop_income,
        "jobs_income": jobs_income,
        "weight_matrix": request.param,
    }


# As defined in reachable_population
modalities = ["Fiets", "Auto", "OV", "Auto_Fiets", "OV_Fiets", "Auto_OV", "Auto_OV_Fiets"]


@pytest.mark.parametrize("selected_income", [None, "laag"], ids=["all-incomes", "single-income"])
def test_reachable_population_selected_income(selected_income, reachable_population_setup):
    from ikob.reachable_population import calculate_reachable_population

    setup = reachable_population_setup
    results = calculate_reachable_population(
        setup["config"], setup["weights"], setup["weights"], selected_income=selected_income
    )

    incomes = {key.income for key in results.cache if key.id == utils.INCOME_VECTOR_RESULT_ID}
    assert incomes == ({selected_income} if selected_income is not None else set(utils.INCOME_GROUPS))


@pytest.mark.parametrize("modality", modalities)
@pytest.mark.parametrize(
    ("income_group", "income_index"), [(income, index) for index, income in enumerate(utils.INCOME_GROUPS)]
)
def test_reachable_population_totals(modality, income_group, income_index, reachable_population_setup):
    """Reachable citizens (potential workforce) totals are independent of job counts and distribution over groups."""
    from ikob.datasource import DataKey

    reachable_populations = reachable_population_setup["reachable_populations"]
    pod = reachable_population_setup["pod"]
    motive = reachable_population_setup["motive"]
    working_pop_income = reachable_population_setup["working_pop_income"]
    weight_matrix = reachable_population_setup["weight_matrix"]

    key = DataKey(
        utils.INCOME_VECTOR_RESULT_ID,
        part_of_day=pod,
        income=income_group,
        group="alle groepen",
        motive=motive,
        modality=modality,
    )
    totals = reachable_populations.get(key)
    expected_totaal = np.array(weight_matrix.T @ working_pop_income[:, income_index].T)
    np.testing.assert_allclose(totals, expected_totaal)


@pytest.mark.parametrize("modality", modalities)
def test_reachable_population_pot_totaal(modality, reachable_population_setup):
    """Pot_totaal csv output shows reachability by income group, independent of distribution over groups."""
    from ikob.datasource import DataKey

    reachable_populations = reachable_population_setup["reachable_populations"]
    pod = reachable_population_setup["pod"]
    motive = reachable_population_setup["motive"]
    working_pop_income = reachable_population_setup["working_pop_income"]
    jobs_income = reachable_population_setup["jobs_income"]
    weight_matrix = reachable_population_setup["weight_matrix"]

    key = DataKey(
        "Pot_totaal",
        part_of_day=pod,
        group="alle groepen",
        motive=motive,
        modality=modality,
    )
    pot_totaal_data = reachable_populations.get(key)
    pot_totaal_expected = np.array(
        [weight_matrix.T @ working_pop_income[:, i].T for i in range(working_pop_income.shape[1])]
    ).T
    # Pot_totaal files get rounded to integers for presentation.
    np.testing.assert_array_equal(pot_totaal_data, np.round(pot_totaal_expected))

    key = DataKey(
        "Pot_totaalproduct",
        part_of_day=pod,
        group="alle groepen",
        motive=motive,
        modality=modality,
    )
    pot_product_data = reachable_populations.get(key)
    # Product should be reachability * jobs per zone and income
    # Pot_totaalproduct files get rounded to integers for presentation.
    np.testing.assert_array_equal(pot_product_data, np.round(pot_totaal_expected * jobs_income))


@pytest.mark.parametrize(
    "reachable_population_setup",
    [np.array([[0.5, 0.5, 0.0], [0.5, 1.0, 0.0], [0.0, 0.0, 1.0]])],
    indirect=True,
    ids=["reachable-neighbor"],
)
def test_reachable_population_with_empty_zones(reachable_population_setup):
    from ikob.datasource import DataKey
    from ikob.reachable_population import calculate_reachable_population

    setup = reachable_population_setup
    setup["working_pop_income"][0] = 0
    results = calculate_reachable_population(
        setup["config"], setup["weights"], setup["weights"], selected_income="laag"
    )
    key = DataKey(
        utils.INCOME_VECTOR_RESULT_ID,
        part_of_day=setup["pod"],
        income="laag",
        group="alle groepen",
        motive=setup["motive"],
        modality="Fiets",
    )
    # The destinations in zone 0 can reach the population in zone 0 and 1 with weight 0.5
    # There is no population in zone 0 so the result is 100 * 0.5 = 50
    np.testing.assert_allclose(results.get(key)[0], 50)
