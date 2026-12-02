#!/usr/bin/env python3
import argparse
import logging
import sys
import threading
from tkinter import BooleanVar, Button, Checkbutton, Frame, LabelFrame, StringVar, Tk, Widget, messagebox

from ikob.combined_weights import calculate_combined_weights
from ikob.competition import assemble_competition_outputs, competition_on_citizens, competition_on_destinations
from ikob.config import widgets
from ikob.datasource import DataSource, DataType
from ikob.distribute_over_groups import distribute_population_over_groups
from ikob.generalized_travel_time import generalized_travel_time
from ikob.ikobconfig import get_config_from_args
from ikob.reachable_destinations import assemble_destination_outputs, calculate_reachable_destinations
from ikob.reachable_population import assemble_population_outputs, calculate_reachable_population
from ikob.single_weights import calculate_single_weights, calculate_single_weights_on_demand
from ikob.utils import INCOME_GROUPS, read_csv

logger = logging.getLogger(__name__)


def run_scripts(
    project_file,
    skip_steps: list[bool] | None = None,
    write_weights: bool = False,
    write_travel_time: bool = False,
    write_intermediate_results: bool = False,
    allow_extra_zone_ids: bool = True,
):
    """
    Run through all steps for a given project.

    Process one income class through all selected stages before releasing its matrices.
    Assemble cross-income output tables from the retained result vectors afterwards.

    For details about the all the steps taken see documentation/IKOB-algorithm.pdf.
    In de docstring of each specific step the relevant section of the documentation is referenced.
    documentation/IKOB-documentation-partially-outdated.pdf is partially outdated, but might still provide some insight into the code.
    Do note that at the very least naming has changed and output is not written to disk after each step any more.

    Args:
        project_file: The path to a JSON project config
        skip_steps: A list of bools to skip that index step
        write_weights: Write out weights results (slow for large projects)
        write_travel_time: Write out travel time results (slow for large projects)
        write_intermediate_results: Write all intermediate results so that a future run can continue on steps computed by this run.
                                    These intermediate results do not contain useful end results.
                                    To continue on weights or travel time steps that output should be enabled too.
        allow_extra_zone_ids: Allow missing/duplicate/extra zone ids in input files.
                              Called allow extra because it allows extra zones that are not in the set of zone ids common to all files.

    The CSV read cache is cleared when the run finishes, including on failure, because files might change in between runs when using the ikob runner gui.
    """
    try:
        return _run_scripts(
            project_file,
            skip_steps,
            write_weights,
            write_travel_time,
            write_intermediate_results,
            allow_extra_zone_ids,
        )
    finally:
        read_csv.cache_clear()


def _run_scripts(
    project_file,
    skip_steps: list[bool] | None = None,
    write_weights: bool = False,
    write_travel_time: bool = False,
    write_intermediate_results: bool = False,
    allow_extra_zone_ids: bool = True,
):
    logger.info("Reading project file: %s.", project_file)
    config, valid = get_config_from_args(project_file, validate_files=True, allow_extra_zone_ids=allow_extra_zone_ids)

    if not valid:
        raise ValueError("Invalid input files, see console warnings.")

    logger.info("Starting simulations...")
    if not skip_steps:
        skip_steps = [False] * 8

    # This used to be step 2, but now that we process each income group separately,
    # it make more sense to do the distribution once before hand
    if not skip_steps[1]:
        distribute_population_over_groups(config)

    reachable_destinations = DataSource(config, DataType.DESTINATIONS)
    reachable_population = DataSource(config, DataType.ORIGINS)
    competition_destinations = DataSource(config, DataType.COMPETITION)
    competition_citizens = DataSource(config, DataType.COMPETITION)

    shared_weights = DataSource(config, DataType.WEIGHTS, has_zone_id_header=True)

    for income in INCOME_GROUPS:
        logger.info("Processing income class: %s", income)
        _run_income(
            config,
            income,
            skip_steps,
            reachable_destinations,
            reachable_population,
            competition_destinations,
            competition_citizens,
            write_weights=write_weights,
            write_travel_time=write_travel_time,
            write_intermediate_results=write_intermediate_results,
            shared_weights=shared_weights,
        )

    # Since we run the steps per income group, we cannot assemble results that combine income groups during the normal steps
    sources_to_store: list[DataSource] = []
    if not skip_steps[4]:
        assemble_destination_outputs(config, reachable_destinations)
        sources_to_store.append(reachable_destinations)
    if not skip_steps[5]:
        assemble_population_outputs(config, reachable_population)
        sources_to_store.append(reachable_population)
    if not skip_steps[6]:
        assemble_competition_outputs(config, competition_destinations, citizens=False)
        sources_to_store.append(competition_destinations)
    if not skip_steps[7]:
        assemble_competition_outputs(config, competition_citizens, citizens=True)
        sources_to_store.append(competition_citizens)

    logger.info("All simulations are completed. Writing output to disk...")
    for source in sources_to_store:
        source.store(write_intermediate_results)
    DataSource.write_output_md(config)


def _run_income(
    config,
    income: str,
    skip_steps: list[bool],
    reachable_destinations: DataSource,
    reachable_population: DataSource,
    competition_destinations: DataSource,
    competition_citizens: DataSource,
    *,
    write_weights: bool,
    write_travel_time: bool,
    write_intermediate_results: bool,
    shared_weights: DataSource,
):
    single_weights: DataSource | None = None
    if not skip_steps[0] and not skip_steps[2]:
        # if we are not skipping step 0 (travel time) and 2 (single weight matrix)
        # we can combine the two steps and directly compute the weight matrices from the input

        # The travel time is still returned here because we might need to write these results to disk
        # The travel time only contains data when write_travel_time is true
        single_weights, travel_time = calculate_single_weights_on_demand(
            config, write_travel_time=write_travel_time, shared_weights=shared_weights, selected_income=income
        )
    elif not skip_steps[0]:
        # if step 0 is not skipped, but step 2 is, we only need to compute the travel time if we want to write the results,
        # since the computation can continue with the step 2 results read from disk
        if write_travel_time:
            travel_time = generalized_travel_time(config, write_travel_time=write_travel_time, selected_income=income)
        else:
            travel_time = None
    else:
        travel_time = DataSource(config, DataType.GENERALIZED_TRAVEL_TIME, has_zone_id_header=True)

    if skip_steps[2]:
        single_weights = DataSource(config, DataType.WEIGHTS, has_zone_id_header=True)
    elif skip_steps[0]:
        # if we do not skip step 2, but we did skip 0, then the travel time must be available
        # otherwise we cannot compute the single weights from the travel time result
        if travel_time is None:
            raise RuntimeError("Travel-time data is unavailable while step 0 is skipped.")
        single_weights = calculate_single_weights(config, travel_time, selected_income=income)

    if single_weights is None:
        raise RuntimeError(f"Single weights are unavailable for the selected pipeline steps: {skip_steps}")

    if not skip_steps[3]:
        combined_weights = calculate_combined_weights(
            config, single_weights, write_weights=write_weights, selected_income=income
        )
    else:
        combined_weights = DataSource(config, DataType.WEIGHTS, has_zone_id_header=True)

    if not skip_steps[4]:
        calculate_reachable_destinations(
            config, single_weights, combined_weights, selected_income=income, results=reachable_destinations
        )

    if not skip_steps[5]:
        calculate_reachable_population(
            config, single_weights, combined_weights, selected_income=income, results=reachable_population
        )

    if not skip_steps[6]:
        competition_on_destinations(
            config,
            single_weights,
            combined_weights,
            reachable_destinations,
            selected_income=income,
            results=competition_destinations,
        )

    if not skip_steps[7]:
        competition_on_citizens(
            config,
            single_weights,
            combined_weights,
            reachable_population,
            selected_income=income,
            results=competition_citizens,
        )

    if write_weights:
        if not skip_steps[2]:
            single_weights.store(write_intermediate_results)
        if not skip_steps[3]:
            combined_weights.store(write_intermediate_results)
    if write_travel_time:
        if travel_time is None:
            logger.warning("Travel time is None while write_travel_time is true. Unable to write travel time results.")
        elif skip_steps[0]:
            logger.warning(
                "Travel time computation is skipped while write_travel_time is true. Unable to write travel time results."
            )
        else:
            travel_time.store(write_intermediate_results)


# User interface
class ConfigApp(Tk):
    PAD_X = 5
    PAD_Y = 5

    stappen = (
        "Gegeneraliseerde reistijd berekenen uit tijd en kosten",
        "Verdeling van de groepen over de buurten of zones",
        "Gewichten (reistijdvervalscurven) voor auto, OV, fiets en E-fiets apart",
        "Maximum gewichten van meerdere modaliteiten",
        "Bereikbaarheid arbeidsplaatsen voor inwoners",
        "Potentie bereikbaarheid voor bedrijven en instellingen",
        "Concurrentiepositie voor bereik arbeidsplaatsen",
        "Concurrentiepositie voor bedrijven qua bereikbaarheid",
    )

    def __init__(self):
        super().__init__()
        self.title("IKOB Runner")
        self._checks = [BooleanVar(value=True) for _ in self.stappen]
        self._configvar = StringVar()
        self._allow_extra_zone_ids = BooleanVar(value=True)
        self._write_weights = BooleanVar(value=False)
        self._write_travel_time = BooleanVar(value=False)
        self._write_intermediate_results = BooleanVar(value=False)
        self.run_button = None
        self.create_widgets()

    def create_widgets(self):
        self.widgets: list[Widget] = []

        frame = Frame()
        frame.pack(expand=1, fill="both", padx=self.PAD_X, pady=self.PAD_Y)

        self.widgets.extend(widgets.pathWidget(frame, "Project", self._configvar, file=True))
        self.widgets.append(frame)

        labels = [stap for stap in self.stappen]
        self.widgets.extend(widgets.checklistWidget(frame, "Stappen", labels, self._checks, row=1, itemsperrow=1))

        run_frame = LabelFrame(master=frame, text="Run configuration", borderwidth=2, padx=5)
        run_frame.grid(row=2, column=0, columnspan=3, sticky="ew", padx=self.PAD_X, pady=self.PAD_Y)
        self.widgets.extend(
            widgets.checkboxWidget(
                run_frame,
                "Allow missing/duplicate/extra zone ids in input files",
                self._allow_extra_zone_ids,
                row=0,
                column=0,
                cspan=1,
            )
        )

        output_frame = LabelFrame(master=frame, text="Extra output (slow for large projects)", borderwidth=2, padx=5)
        output_frame.grid(row=3, column=0, columnspan=3, sticky="ew", padx=self.PAD_X, pady=self.PAD_Y)
        self.widgets.append(output_frame)

        self.widgets.extend(
            widgets.checkboxWidget(output_frame, "Write weights", self._write_weights, row=0, column=0, cspan=1)
        )
        self.widgets.extend(
            widgets.checkboxWidget(output_frame, "Write travel time", self._write_travel_time, row=0, column=1, cspan=1)
        )

        cb = Checkbutton(
            master=output_frame,
            text="Write all intermediate results so that a future run can continue on steps computed by this run.\n"
            "These intermediate results do not contain useful end results.\n"
            "To continue on weights or travel time steps that output should be enabled too.",
            variable=self._write_intermediate_results,
            anchor="w",
            justify="left",
        )
        cb.grid(row=1, column=0, columnspan=2, sticky="w", padx=8)
        self.widgets.append(cb)

        button = Button(master=frame, text="Start", command=lambda: threading.Thread(target=self.run_cmd).start())
        button.grid(row=4, column=2, sticky="ew", padx=self.PAD_X, pady=self.PAD_Y)
        self.run_button = button
        self.widgets.append(button)

    def run_cmd(self):
        project_file = self._configvar.get()

        # Skip the test when its _not_ selected.
        skip_steps = [not check.get() for check in self._checks]

        # Disable the run button while the scripts are running
        # to prevent users launching many run_scripts instances.
        if self.run_button is None:
            raise ValueError("attempt to disable run button, but run button is None.")
        self.run_button.configure(state="disabled")

        try:
            run_scripts(
                project_file,
                skip_steps,
                write_weights=self._write_weights.get(),
                write_travel_time=self._write_travel_time.get(),
                write_intermediate_results=self._write_intermediate_results.get(),
                allow_extra_zone_ids=self._allow_extra_zone_ids.get(),
            )
        except BaseException as err:  # noqa: BLE001
            msg = f"An error occurred: {err}"
            messagebox.showerror(title="FOUT", message=msg)
        else:
            msg = "Alle stappen zijn succesvol uitgevoerd."
            messagebox.showinfo(title="Gereed", message=msg)

        # After success/error the run button can be re-enabled.
        self.run_button.configure(state="active")


def main():
    parser = argparse.ArgumentParser(prog="ikobrunner", description="Launch the IKOB runner GUI.")
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Display logging messages over stdout.",
    )
    parser.add_argument(
        "-p",
        "--project",
        help="Optional path to the project to execute. No Gui is shown if provided, and every ikob step is executed.",
    )
    args = parser.parse_args()

    if args.verbose:
        logging.basicConfig(
            stream=sys.stdout, level=logging.INFO, format="%(asctime)s - %(levelname)s - %(name)s \t -  %(message)s"
        )
    if not args.project:
        App = ConfigApp()
        App.mainloop()
    else:
        run_scripts(args.project)
        logger.info("Alle steps successfully executed.")


if __name__ == "__main__":
    main()
