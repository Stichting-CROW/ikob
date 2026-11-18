import logging

from scipy import sparse

from ikob import utils
from ikob.datasource import DataKey, DataSource, DataType
from ikob.utils import INCOME_GROUPS

logger = logging.getLogger(__name__)


def component_preference(component, preference):
    if component == "Fiets":
        return "Fiets" if preference == "Fiets" else ""
    return preference


class CombinedWeightsSource(DataSource):
    """Compute combined weights from single weights when they are requested."""

    # cutoff determined experimentally
    MATRIX_NUM_NON_ZERO_CACHE_CUTOFF = 5_000_000

    def __init__(self, config, single_weights: DataSource):
        super().__init__(config, DataType.WEIGHTS, has_zone_id_header=True)
        self.single_weights = single_weights

    def get(self, key: DataKey):

        if key in self.cache:
            return self.cache[key]

        components = key.id.removesuffix("_vk").split("_")
        if (
            key.subtopic != "combinaties"
            or not components
            or any(
                component not in {"Auto", "GeenAuto", "GeenRijbewijs", "GratisAuto", "OV", "GratisOV", "Fiets"}
                for component in components
            )
        ):
            raise ValueError(f"Key not meant for combined weights source given to combined weights source. Key {key}")

        result = None
        for component in components:
            component_key = DataKey(
                f"{component}_vk",
                part_of_day=key.part_of_day,
                regime=key.regime,
                motive=key.motive,
                preference=component_preference(component, key.preference),
                income=key.income,
                fuel_kind=key.fuel_kind if component == "Auto" else "",
            )
            try:
                matrix = self.single_weights.get(component_key)
            except (FileNotFoundError, OSError) as error:
                raise KeyError(f"Missing single weight {component_key} required for combined weight {key}") from error
            result = sparse.csr_matrix(matrix) if result is None else sparse_elementwise_max(result, matrix)

        if result is None:
            raise KeyError(f"Cannot compute combined weight key: {key}")

        # Only cache if the matrix is sufficiently small to limit memory usage on large projects
        if result.nnz <= CombinedWeightsSource.MATRIX_NUM_NON_ZERO_CACHE_CUTOFF:
            self.cache[key] = result

        return result


def sparse_elementwise_max(left, right) -> sparse.csr_matrix:
    """Return elementwise max, converting the input to a sparse matrix if necessary and returning a CSR matrix."""
    left_sparse = left if sparse.issparse(left) else sparse.csr_matrix(left)
    right_sparse = right if sparse.issparse(right) else sparse.csr_matrix(right)
    return left_sparse.maximum(right_sparse).tocsr()


def has_preference(kind_car, kind_pt, preference):
    if kind_car == "GeenAuto" or kind_car == "GeenRijbewijs":
        if preference == "Auto":
            return False
        else:
            if kind_pt == "GratisOV":
                return preference == "OV"
            else:
                return True
    elif kind_car == "GratisAuto":
        if kind_pt == "GratisOV":
            return preference == "Neutraal"
        else:
            return preference == "Auto"
    elif kind_pt == "GratisOV":
        return preference == "OV"
    else:
        return True


def calculate_combined_weights(
    config, single_weights: DataSource, write_weights: bool = False, *, selected_income: str | None = None
) -> DataSource:
    combined_weights = CombinedWeightsSource(config, single_weights)
    if write_weights:
        _materialize_combined_weights(config, single_weights, combined_weights, selected_income=selected_income)
    return combined_weights


def get_weight_matrix(
    single_weights: DataSource,
    combined_weights: DataSource,
    group,
    modality,
    motive,
    regime,
    part_of_day,
    income,
    ratio_electric: float,
):
    weights, key, electric_key = weight_matrix_request(
        single_weights,
        combined_weights,
        group,
        modality,
        motive,
        regime,
        part_of_day,
        income,
        ratio_electric,
    )
    return load_weight_matrix(weights, key, electric_key, ratio_electric)


def load_weight_matrix(weights: DataSource, key: DataKey, electric_key: DataKey | None, ratio_electric: float):
    matrix = weights.get(key)
    if electric_key is None or ratio_electric == 0:
        return matrix
    matrix_electric = weights.get(electric_key)
    return ratio_electric * matrix_electric + (1 - ratio_electric) * matrix


def weight_matrix_request(
    single_weights: DataSource,
    combined_weights: DataSource,
    group,
    modality,
    motive,
    regime,
    part_of_day,
    income,
    ratio_electric: float,
) -> tuple[DataSource, DataKey, DataKey | None]:
    preference = utils.find_preference(group, modality)

    if modality == "Fiets" or modality == "EFiets":
        preference_bike = "Fiets" if preference == "Fiets" else ""
        key = DataKey(
            f"{modality}_vk",
            part_of_day=part_of_day,
            regime=regime,
            motive=motive,
            preference=preference_bike,
            income=income,
        )
        return single_weights, key, None

    single_group = utils.single_group(modality, group)
    combined_group = utils.combined_group(modality, group)

    if modality == "Auto" and "WelAuto" in group or combined_group[0] == "A":
        subtopic = "" if modality == "Auto" else "combinaties"
        weights = single_weights if modality == "Auto" else combined_weights
        string = single_group if modality == "Auto" else combined_group
        key = DataKey(
            f"{string}_vk",
            part_of_day=part_of_day,
            regime=regime,
            motive=motive,
            preference=preference,
            income=income,
            subtopic=subtopic,
            fuel_kind="fossiel",
        )
        if ratio_electric == 0:
            return weights, key, None
        electric_key = DataKey(
            f"{string}_vk",
            part_of_day=part_of_day,
            regime=regime,
            motive=motive,
            preference=preference,
            income=income,
            subtopic=subtopic,
            fuel_kind="elektrisch",
        )
        fossil_key = key
        return weights, fossil_key, electric_key

    if modality == "Auto" or modality == "OV":
        key = DataKey(
            f"{single_group}_vk",
            part_of_day=part_of_day,
            regime=regime,
            motive=motive,
            preference=preference,
            income=income,
        )
        return single_weights, key, None

    key = DataKey(
        f"{combined_group}_vk",
        part_of_day=part_of_day,
        regime=regime,
        motive=motive,
        preference=preference,
        income=income,
        subtopic="combinaties",
    )
    return combined_weights, key, None


def _materialize_combined_weights(
    config, single_weights: DataSource, combined_weights: DataSource, *, selected_income: str | None = None
) -> None:
    """
    From weights for single travel modes to combined weights.

    Corresponds to section D3 in the IKOB-algorithm.pdf

    Travelers are expected to always take the travel mode of least resistance (highest weight) available.
    i.e. the maximum weight over the available travel modes is taken here.
    """
    logger.info("Starting step: Maximum weights by multiple modalities.")

    project_config = config["project"]
    skims_config = config["skims"]

    motive_name = project_config["motief"]["naam"]
    regimes = project_config["beprijzingsregime"]
    part_of_days = skims_config["dagsoort"]

    assert selected_income is None or selected_income in INCOME_GROUPS, (
        f"Selected income must either be None or one of {INCOME_GROUPS}"
    )
    incomes = [selected_income] if selected_income is not None else INCOME_GROUPS
    preferences = ["Auto", "Neutraal", "Fiets", "OV"]
    modalities_bike = ["Fiets"]
    car_kinds = ["Auto", "GeenAuto", "GeenRijbewijs", "GratisAuto"]
    pt_kinds = ["OV", "GratisOV"]
    fuel_kinds = ["fossiel", "elektrisch"]

    for part_of_day in part_of_days:
        for income in incomes:
            for preference in preferences:
                for modality_bike in modalities_bike:
                    for pt_kind in pt_kinds:
                        if not has_preference("Auto", pt_kind, preference):
                            continue

                        preference_bike = "Fiets" if preference == "Fiets" else ""
                        key = DataKey(
                            f"{modality_bike}_vk",
                            part_of_day=part_of_day,
                            preference=preference_bike,
                            income=income,
                            regime=regimes,
                            motive=motive_name,
                        )
                        bike_matrix = single_weights.get(key)

                        key = DataKey(
                            f"{pt_kind}_vk",
                            part_of_day=part_of_day,
                            preference=preference,
                            income=income,
                            regime=regimes,
                            motive=motive_name,
                        )
                        pt_matrix = single_weights.get(key)

                        max_matrix = sparse_elementwise_max(bike_matrix, pt_matrix)
                        key = DataKey(
                            f"{pt_kind}_{modality_bike}_vk",
                            part_of_day=part_of_day,
                            income=income,
                            regime=regimes,
                            motive=motive_name,
                            preference=preference,
                            subtopic="combinaties",
                        )
                        # Max weight of taking either pt or the bike
                        combined_weights.set(key, max_matrix)

                    for car_kind in car_kinds:
                        if not has_preference(car_kind, "OV", preference):
                            continue

                        preference_bike = "Fiets" if preference == "Fiets" else ""
                        key = DataKey(
                            f"{modality_bike}_vk",
                            part_of_day=part_of_day,
                            preference=preference_bike,
                            income=income,
                            regime=regimes,
                            motive=motive_name,
                        )
                        bike_matrix = single_weights.get(key)

                        if car_kind == "Auto":
                            for fuel_kind in fuel_kinds:
                                key = DataKey(
                                    f"{car_kind}_vk",
                                    part_of_day=part_of_day,
                                    preference=preference,
                                    income=income,
                                    regime=regimes,
                                    motive=motive_name,
                                    fuel_kind=fuel_kind,
                                )
                                car_matrix = single_weights.get(key)

                                max_matrix = sparse_elementwise_max(bike_matrix, car_matrix)
                                key = DataKey(
                                    f"{car_kind}_{modality_bike}_vk",
                                    part_of_day=part_of_day,
                                    income=income,
                                    regime=regimes,
                                    motive=motive_name,
                                    preference=preference,
                                    subtopic="combinaties",
                                    fuel_kind=fuel_kind,
                                )
                                # Max weight of taking either the car or the bike
                                combined_weights.set(key, max_matrix)
                        else:
                            key = DataKey(
                                f"{car_kind}_vk",
                                part_of_day=part_of_day,
                                preference=preference,
                                income=income,
                                regime=regimes,
                                motive=motive_name,
                            )
                            car_matrix = single_weights.get(key)

                            max_matrix = sparse_elementwise_max(bike_matrix, car_matrix)
                            key = DataKey(
                                f"{car_kind}_{modality_bike}_vk",
                                part_of_day=part_of_day,
                                income=income,
                                regime=regimes,
                                motive=motive_name,
                                preference=preference,
                                subtopic="combinaties",
                            )
                            # Max weight of taking either the car or the bike
                            combined_weights.set(key, max_matrix)

                for pt_kind in pt_kinds:
                    for car_kind in car_kinds:
                        if not has_preference(car_kind, pt_kind, preference):
                            continue

                        key = DataKey(
                            f"{pt_kind}_vk",
                            part_of_day=part_of_day,
                            preference=preference,
                            income=income,
                            regime=regimes,
                            motive=motive_name,
                        )
                        pt_matrix = single_weights.get(key)

                        if car_kind == "Auto":
                            for fuel_kind in fuel_kinds:
                                key = DataKey(
                                    f"{car_kind}_vk",
                                    part_of_day=part_of_day,
                                    preference=preference,
                                    income=income,
                                    regime=regimes,
                                    motive=motive_name,
                                    fuel_kind=fuel_kind,
                                )
                                car_matrix = single_weights.get(key)
                                max_matrix = sparse_elementwise_max(pt_matrix, car_matrix)
                                key = DataKey(
                                    f"{car_kind}_{pt_kind}_vk",
                                    part_of_day=part_of_day,
                                    income=income,
                                    regime=regimes,
                                    motive=motive_name,
                                    preference=preference,
                                    subtopic="combinaties",
                                    fuel_kind=fuel_kind,
                                )
                                # Max weight of taking either the car or pt
                                combined_weights.set(key, max_matrix)
                        else:
                            key = DataKey(
                                f"{car_kind}_vk",
                                part_of_day=part_of_day,
                                preference=preference,
                                income=income,
                                regime=regimes,
                                motive=motive_name,
                            )
                            car_matrix = single_weights.get(key)

                            max_matrix = sparse_elementwise_max(pt_matrix, car_matrix)
                            key = DataKey(
                                f"{car_kind}_{pt_kind}_vk",
                                part_of_day=part_of_day,
                                income=income,
                                regime=regimes,
                                motive=motive_name,
                                preference=preference,
                                subtopic="combinaties",
                            )
                            # Max weight of taking either the car or pt
                            combined_weights.set(key, max_matrix)

                for modality_bike in modalities_bike:
                    for pt_kind in pt_kinds:
                        for car_kind in car_kinds:
                            if not has_preference(car_kind, pt_kind, preference):
                                continue

                            preference_bike = "Fiets" if preference == "Fiets" else ""
                            key = DataKey(
                                f"{modality_bike}_vk",
                                part_of_day=part_of_day,
                                preference=preference_bike,
                                income=income,
                                regime=regimes,
                                motive=motive_name,
                            )
                            bike_matrix = single_weights.get(key)

                            key = DataKey(
                                f"{pt_kind}_vk",
                                part_of_day=part_of_day,
                                preference=preference,
                                income=income,
                                regime=regimes,
                                motive=motive_name,
                            )
                            pt_matrix = single_weights.get(key)

                            if car_kind == "Auto":
                                for fuel_kind in fuel_kinds:
                                    key = DataKey(
                                        f"{car_kind}_vk",
                                        part_of_day=part_of_day,
                                        preference=preference,
                                        income=income,
                                        regime=regimes,
                                        motive=motive_name,
                                        fuel_kind=fuel_kind,
                                    )
                                    car_matrix = single_weights.get(key)

                                    max_matrix = sparse_elementwise_max(
                                        sparse_elementwise_max(car_matrix, bike_matrix), pt_matrix
                                    )
                                    key = DataKey(
                                        f"{car_kind}_{pt_kind}_{modality_bike}_vk",
                                        part_of_day=part_of_day,
                                        income=income,
                                        regime=regimes,
                                        motive=motive_name,
                                        preference=preference,
                                        subtopic="combinaties",
                                        fuel_kind=fuel_kind,
                                    )
                                    # Max weight of taking either the car or pt or the bike
                                    combined_weights.set(key, max_matrix)
                            else:
                                key = DataKey(
                                    f"{car_kind}_vk",
                                    part_of_day=part_of_day,
                                    preference=preference,
                                    income=income,
                                    regime=regimes,
                                    motive=motive_name,
                                )
                                car_matrix = single_weights.get(key)

                                max_matrix = sparse_elementwise_max(
                                    sparse_elementwise_max(car_matrix, bike_matrix), pt_matrix
                                )
                                key = DataKey(
                                    f"{car_kind}_{pt_kind}_{modality_bike}_vk",
                                    part_of_day=part_of_day,
                                    income=income,
                                    regime=regimes,
                                    motive=motive_name,
                                    preference=preference,
                                    subtopic="combinaties",
                                )
                                # Max weight of taking either the car or pt or the bike
                                combined_weights.set(key, max_matrix)
