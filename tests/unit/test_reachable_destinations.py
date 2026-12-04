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
def reachable_destinations_setup(request, monkeypatch, segs_capture):
    """Common setup for employment opportunities tests.

    The setup regards reachable jobs by the working population"""
    import ikob.reachable_destinations as rd

    pod = "Restdag"
    motive = "werk or something else"
    regime = "Basis"

    # Working population size should not matter for total employment opportunities.
    working_pop_income = np.array(
        [
            [50.0, 50.0, 0, 100.0],
            [100.0, 100.0, 0, 200.0],
            [75.0, 75.0, 0, 150.0],
        ]
    )

    # All zones have the same job opportunities for low income.
    jobs_income = np.array(
        [
            [100.0, 0.0, 0.0, 40.0],
            [100.0, 0.0, 0.0, 20.0],
            [80.0, 0.0, 0.0, 30.0],
        ]
    )

    # Distribution matrix for target group: 3 zones × 60 columns (15 per income class).
    # The distribution over the groups should be inline with the actual working population.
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

    # Use the parametrized weight matrix
    monkeypatch.setattr(rd, "load_weight_matrix", lambda *args, **kwargs: request.param)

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

    reachable_destinations = rd.calculate_reachable_destinations(config, _Weights(), _Weights())  # type: ignore

    return {
        "config": config,
        "weights": _Weights(),
        "reachable_destinations": reachable_destinations,
        "pod": pod,
        "motive": motive,
        "working_pop_income": working_pop_income,
        "jobs_income": jobs_income,
        "weight_matrix": request.param,
    }


# As defined in reachable_destinations
modalities = ["Fiets", "Auto", "OV", "Auto_Fiets", "OV_Fiets", "Auto_OV", "Auto_OV_Fiets"]


@pytest.mark.parametrize("selected_income", [None, "laag"], ids=["all-incomes", "single-income"])
def test_reachable_destinations_selected_income(selected_income, reachable_destinations_setup):
    from ikob.reachable_destinations import calculate_reachable_destinations

    setup = reachable_destinations_setup
    results = calculate_reachable_destinations(
        setup["config"], setup["weights"], setup["weights"], selected_income=selected_income
    )

    incomes = {key.income for key in results.cache if key.id == utils.INCOME_VECTOR_RESULT_ID}
    assert incomes == ({selected_income} if selected_income is not None else set(utils.INCOME_GROUPS))


@pytest.mark.parametrize("modality", modalities)
@pytest.mark.parametrize(
    ("income_group", "income_index"), [(income, index) for index, income in enumerate(utils.INCOME_GROUPS)]
)
def test_reachable_destinations_totals(modality, income_group, income_index, reachable_destinations_setup):
    """Reachable employment opportunities totals are independent of working population size and distribution over groups."""
    from ikob.datasource import DataKey

    reachable_destinations = reachable_destinations_setup["reachable_destinations"]
    pod = reachable_destinations_setup["pod"]
    motive = reachable_destinations_setup["motive"]
    jobs_income = reachable_destinations_setup["jobs_income"]
    weight_matrix = reachable_destinations_setup["weight_matrix"]

    key = DataKey(
        utils.INCOME_VECTOR_RESULT_ID,
        part_of_day=pod,
        income=income_group,
        group="alle groepen",
        motive=motive,
        modality=modality,
    )
    totals = reachable_destinations.get(key)

    # Intended behavior: each zone reaches its own jobs, multiplied by the weight
    expected_totaal = weight_matrix @ jobs_income[:, income_index]
    np.testing.assert_allclose(totals, expected_totaal)


@pytest.mark.parametrize("modality", modalities)
def test_reachable_destinations_ontpl_totaal(modality, reachable_destinations_setup):
    """Ontpl_totaal csv output shows reachability by income group, independent of distribution over groups."""
    from ikob.datasource import DataKey

    reachable_destinations = reachable_destinations_setup["reachable_destinations"]
    pod = reachable_destinations_setup["pod"]
    motive = reachable_destinations_setup["motive"]
    working_pop_income = reachable_destinations_setup["working_pop_income"]
    jobs_income = reachable_destinations_setup["jobs_income"]
    weight_matrix = reachable_destinations_setup["weight_matrix"]

    key = DataKey(
        "Ontpl_totaal",
        part_of_day=pod,
        group="alle groepen",
        motive=motive,
        modality=modality,
    )
    ontpl_totaal_data = reachable_destinations.get(key)
    # Ontpl_totaal is the Totaal values for each income group stacked by zone
    # Each Totaal[income_group] = weight_matrix @ jobs_income[:, income_group]
    ontpl_totaal_expected = np.array([weight_matrix @ jobs_income[:, i] for i in range(jobs_income.shape[1])]).T
    # Output files get rounded to integers for presentation
    np.testing.assert_allclose(ontpl_totaal_data, np.round(ontpl_totaal_expected))

    key = DataKey(
        "Ontpl_totaalproduct",
        part_of_day=pod,
        group="alle groepen",
        motive=motive,
        modality=modality,
    )
    ontpl_product_data = reachable_destinations.get(key)
    # Product should be ontpl_totaal * working_population per zone and income
    # Output files get rounded to integers for presentation
    np.testing.assert_allclose(ontpl_product_data, np.round(ontpl_totaal_expected * working_pop_income))


@pytest.mark.parametrize(
    "reachable_destinations_setup",
    [np.array([[0.5, 0.5, 0.0], [0.5, 1.0, 0.0], [0.0, 0.0, 1.0]])],
    indirect=True,
    ids=["reachable-neighbor"],
)
def test_reachable_destinations_from_zone_without_residents(reachable_destinations_setup):
    from ikob.datasource import DataKey
    from ikob.reachable_destinations import calculate_reachable_destinations

    setup = reachable_destinations_setup
    setup["working_pop_income"][0] = 0
    results = calculate_reachable_destinations(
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
    # zone 0 can reach zone 0 and 1, each with weight 0.5 and with 100 jobs.
    # The reach is nonzero even though there is no population in zone 0
    assert results.get(key)[0] == pytest.approx(0.5 * 100 + 0.5 * 100)
