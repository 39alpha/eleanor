# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [v0.26.1] - 2026-12-18

### Added

- **Require eq36==0.6.**

## [v0.26.0] - 2026-12-15

### Added

- **Require eq36==0.5.**
- **`overall_affinity` to `es.Point`.**
- **Add kinetic rates and surface area to `es.Reactant`.**

### Changed

- **Replace `eleanor.kernel.eq36.exec`** with `eq36.runners`.
- **Replace `eleanor.kernel.eq36.parsers`** with `eq36.outputs`.
- **Replace `eleanor.kernel.eq36.kernel` input file handling** with `eq36.inputs`.
- **Replace `eleanor.kernel.eq36.lib`** with `eq36.outputs.data1`

## [v0.25.0] - 2026-10-13

### Added

- **Enable suppression of `-v` and error handling in `eleanor.cli.command` helpers** for cases in
  which a command or group need to explicitly disable them.

### Fixed

- **`CombinedReactantComponent.from_dict` reads `ParameterOrSource` `fraction`** to support
  round-tripping.
- **`CombinedReactantComponent.__init__` validates `fraction`** ensuring it is in [0, 1] and warning
  at the boundaries.

## [v0.24.0] - 2026-10-12

### Added

- **`eleanor postgres export duckdb`** exports a PostgreSQL database out as either a DuckDB database
  or a DuckDB-importable parquet, CSV or JSON hive.
- **`eleanor postgres dump vs`** writes a stored variable space point back out as a runnable YAML or
  JSON file.
- **`SystemCount` or `SampleDensity` sampling** via the `simulation_size` argument of `Eleanor.run`
  and `Eleanor.process`.
- **`-n/--count` and `-t/--density`** flags added to `eleanor run` to allow the user to specify
  either the number of systems or the sampling density at the command line.
- **`Order.dimensions`** counts the order's variable parameters.
- **`EleanorWarning` when the navigator's total differs from the requested simulation size,** and
  when the number of points it produces differs from that total.
- **`eleanor order volume`** to compute and print the volume of an order.
- **`eleanor.util.raise_field_error`** to centralize field related error messaging.
- **Accept both `-h` and `--help`** for all subcommands.
- **`eleanor run -` and `eleanor order volume -`** read the order from stdin
- **`Order.from_*` and `load_order` accept streams** as well as paths; the string loaders accept
  bytes.
- **`eleanor.order.detect_format`** picks an order's format from its extension, else its content.
- **`eleanor.cli.command`** provides `command` and `group` decorators that give every command
  `-v/--verbose` and uniform error reporting.
- **`-v/--verbose` is accepted at any level**, e.g. `eleanor -v run` or `eleanor run -v`.

### Changed

- **Require `click>=8.5`.**
- **`eleanor run -n <num_workers>` renamed to `eleanor run -m <num_workers>`.**
- **`Eleanor.run` and `Eleanor.process` reduce the simulation size to one system** when the volume
  of the order being run is zero.
- **Navigator API v2.** `navigate` and `num_systems` take a `SimulationSize` in place of `scale`;
  v1 navigators are rejected.
- **Lattice navigators treat the simulation size as a target total** and derive their
  per-parameter scale from it.
- **A navigator that produces more points than `num_systems` warns** rather than raises.
- **`eleanor run` sets the exit code to 1** when exiting with an error.
- **`eleanor postgres` subcommands no longer require a config file** and assume a localhost server
  with the login user's credentials. The `-d/--database` option must be provided in this case.
- **Order files with a missing or unrecognized extension** are loaded by detecting their format.
- **`Order.from_file`, `from_yaml`, `from_toml` and `from_json` take `source`** in place of `fname`.
  `from_file`'s `fname=` now only names the source and hints at its format.
- **Order loaders no longer wrap parser and decode errors** in `EleanorError`.
- **CLI errors are a single line;** pass `-v` for the full traceback.

### Removed

- **`eleanor.util.norm_list`.** It had no callers.
- **Positional `SIMULATION_SIZE` argument from `eleanor run`.** Use `--count` or `--density` to
  specify the simulation size.
- **`eleanor postgres schema` no longer accepts options.**

## [v0.23.0] - 2026-10-02

### Added

- **`kernel.data1_file` is read from the order file.** An explicit path skips the usual
  temperature-pressure search of the data1 directory; a relative one resolves against that
  directory, an absolute one is honoured, and recorded, as written.
- **`eleanor postgres dump order`** writes a stored order back out as a runnable YAML or JSON file.
- **`eleanor.parameters.parameter_space_volume`**, the shared implementation behind the `Order`,
  reactant and constraint volumes.
- **`ConstraintConfig.parameters`** reports a constraint's own parameters, as `KernelConfig` already
  does for the kernel's.

### Changed

- **Data1 paths the kernel selects are recorded relative to the data1 directory.** An order stored
  by a run no longer carries a host-specific absolute path, so it names the same data1 file on
  another machine. Scratch archives mirror that relative layout.
- **Move `eleanor postgres scratch` to `eleanor postgres dump scratch`**. The `postgres dump`
  command group is intended for dumping data from the database, so `scratch` belongs under it.
- **`volume()` measures the variable subspace.** Fixed parameters no longer count, so an order,
  reactant or constraint with nothing to vary has a volume of `0` rather than `1`, and a solid
  solution or combined reactant multiplies its variable parameters instead of summing them.
- **`AbstractReactant.volume` is concrete**, computed from `parameters()`; a third-party reactant
  no longer implements it.
- **`NormalParameter.range` reports its bounds** rather than always `(-inf, inf)`.
- **`NormalParameter.in_domain` enforces its bounds** rather than accepting everything.
- **A degenerate `NormalParameter` refines to a `ValueParameter`.** A zero stddev, or equal bounds,
  collapses to a fixed parameter as a zero-width range or single-valued list already does.
- **`ConstraintConfig.from_dict` parses a constraint's local parameters.** For `linear` that is
  `constant`, so `args["constant"]` holds a `Parameter` rather than the raw specification.
- **`Order.parameters` includes its constraints' local parameters**, so `Order.volume` counts a
  variable constraint constant that it previously ignored.
- **A kernel admits its constraints with `PointBuilder.add_constraint`.** Appending to
  `point_builder.constraints` leaves the constraint's own parameters out of the registry, so a
  kernel constraint owning one could not be resolved.

### Removed

- **`eleanor.util.mapreduce`.** Its callers no longer use it, so it's been removed.

### Fixed

- **Do not parse Grand Summary of Solid Phases** from EQ6 output. Those values include the quantity
  of reactant remaining which makes identifying alteration products tricky.
- **`TemperatureRangeConstraint` no longer rejects or widens a temperature when no data1 file has a
  `tp_curve`.** Its bound sentinels are ordered, leaving the parameter untouched, which means the
  constraint is treated as "no constraint".
- **`NormalParameter.lattice` no longer returns `-inf`** when the bounds sit more than about eight
  standard deviations from the mean; it inverts the truncated distribution directly.
- **A completed run's progress bars close at 100%.** `num_systems` is an upper bound, so a bar
  declared against it used to stall short; the total is now pinned to the count actually reached.
  An interrupted run keeps its declared total, so a partial run still reads as partial.

## [v0.22.0] - 2026-09-28

### Added

- **Orders carry a top-level `seed`**, generated when omitted, and expose an `Order.rng` seeded
  from it. The navigators draw from that generator, so a run reproduces from its recorded seed.
- **`eleanor run --seed INT`** overrides the order's seed for one run, without editing the order
  file. Every run draws from the start of the stream, so a fresh seed samples new points.
- **`Order`'s file loaders accept the same overrides as `from_dict`.** `from_yaml`, `from_toml`,
  `from_json`, their string variants, `from_file` and `load_order` all forward `seed`, `tags`,
  `create_date` and `vs_points`, so a caller no longer has to mutate the order after parsing it.

### Changed

- **CsvSink now uses uuid7 ids** for consistency with the PostgresSink.
- **PostgreSQL primary keys are UUIDs.** `orders`, `variable_space`, `suppressions`,
  `special_reactants`, `solid_solution_reactants`, `equilibrium_space` and
  `equilibrium_solid_solutions` carry a UUIDv7 Eleanor generates, rather than an integer the
  database assigns.
- **Tables nothing refers to no longer carry an `id`.** Seventeen leaf tables -- `elements`,
  `species` and `equilibrium_aqueous_species` among them -- are only ever reached through their
  parent, so the surrogate key was dead weight.
- **`eleanor postgres scratch` takes a UUID.** Its `VS_ID` argument was an integer
  `variable_space.id`; it is now that row's UUID. A script still passing an integer fails with an
  `EleanorError` rather than quietly finding nothing.
- **Postgres bulk-load optimization is on by default.** A `postgres` sink now drops its secondary
  indexes and constraints for the run and rebuilds them at finalize; `--no-bulk-load` or
  `bulk_load_optimization: false` keeps them in place.
- **`require_int_order_id` is now `eleanor.util.require_int_id`**, joined by a `require_uuid_id`
  for the sinks whose ids are UUIDs. Neither is re-exported from `eleanor.output`.
- **Plugin settings parse nested as well as inline.** `kernel`, `navigator`, `executor` and
  `output` accept a `settings:` block, `constraints` an `args:` block, reactants a list, and
  suppressions an `exceptions` key; mixing the two forms in one block is rejected. An order dumped
  from `orders.raw` now re-parses to the same order.
- **`ConstraintConfig.args` no longer carries `kind`.** `{kind: linear, terms: [...]}` yields
  `args == {"terms": [...]}` rather than the whole block.
- **`migrate --verify` and `doctor` check column types and nullability**, not just that declared
  columns exist. A database diverging from `TABLES` now reports drift where it verified clean.
- **`Parameter.random` takes an optional `rng`**, defaulting to `None` for the previous
  global-state behaviour. Subclasses overriding `random` must accept it.
- **`AbstractLatticeNavigator.generate` takes a required `rng` keyword.** `iterate` hands it the
  order's generator, so subclasses must accept it: `RandomLatticeNavigator` draws from it, and
  `LatticeNavigator`, being deterministic, ignores it.
- **`AbstractReactant.type` is a dataclass field, not an abstract property**, so it survives
  `asdict`. Subclasses pass their type to `super().__init__` instead of overriding a property.

### Removed

- **Resumable orders.** Every run allocates a fresh id from every sink. Gone with it:
  `--order-id`, `Eleanor.run(resume_id=...)`, `begin_run`'s `requested_id` argument and
  `AbstractOutputSink.supports_resume`; third-party sinks must drop `requested_id`.
- **`order_versions` in the `csv` sink's sidecar**, replaced by a single `eleanor_version` string:
  with nothing to resume, the only version that matters is the one that wrote the file.
  `initialize` refuses to append to a file written by a different version.

### Fixed

- **EQ6 outputs with suppressed solid solutions now parse.** Previously, the parser would search for
  the solid solution product phases and hit EOF.

## [v0.21.1] - 2026-09-10

### Fixed

- **Solid solution reactant end member fractions are written in the columns EQ6 expects.** Each end
  member line in the EQ6 input carried ten extra spaces between the name field and the mole
  fraction, putting the value in column 42 rather than the column 32 EQ6's own pickup files use.

## [v0.21.0] - 2026-09-09

### Added

- **A run can drive several output sinks at once.** `output` accepts a list of sink blocks as well
  as a single one, each with an optional `name` defaulting to its `kind`; every sink receives every
  computed point.
- **`--timing` flag on `eleanor run`** prints a wall-clock attribution of the dispatch loop to
  stderr when the run finishes.
- **`id_columns` on the `csv` sink** emits the sink's own identity columns -- `order_id` and/or
  `point_id` -- ahead of the query's columns. Identity is not part of the object graph EQL projects,
  so it is declared in settings rather than as a query path.

### Changed

- **`Eleanor.run` returns `dict[str, object]`** -- each sink's allocated id, keyed by sink name.
- **`Eleanor(output_sink=...)` and `Eleanor.run(output_sink=...)` accept a mapping of name to
  sink** as well as a single sink.
- **`Config.output` is a `list[OutputSinkConfig]`**, empty rather than `None` when no sink is
  configured.
- **`--order-id` is repeatable and takes `SINK=ID`** when more than one is given.
- **Output sinks own the run id, and it need not be an integer.** `begin_run` takes a keyword-only
  `requested_id: str | None` and `Eleanor.run` a matching `resume_id: str | None`, carrying the raw
  `--order-id` token for the sink to interpret in its own id space -- an integer for `postgres`,
  `memory` and `null`, a UUID for `csv`. One contract now applies to every sink: no token allocates
  a fresh id, a token naming a run the sink holds resumes it, and a malformed or unknown token
  raises `EleanorError`. Previously the PostgreSQL sink silently inserted a *new* order when the
  requested id matched no row.
- **`AbstractOutputSink` is generic in the id type it issues**, as `AbstractOutputSink[IdT]`.
- **`CsvSink` issues UUIDs rather than `max(seen) + 1` integers**, so two runs appending to one file
  cannot collide. Its `_schema.yaml` sidecar keys `vs_points_seen` and `order_versions` by the
  string form of the id, and binary-asset filenames embed the UUID.
- **`AbstractOutputSink.write_batch` is replaced by `prepare_batch` + `commit_batch`.**
  `prepare_batch` runs in a worker process, with the full compute graph available, and reduces it
  to a compact payload; `commit_batch` durably persists that payload, in the worker when
  `supports_worker_commit()` is `True` and in the parent otherwise. Every sink must now be picklable
  *and* importable by name. See `docs/plugins.qmd` for the migration shape.
- **`supports_worker_writes()` is renamed `supports_worker_commit()`**, and the
  `support_worker_writes` setting on the null and memory sinks becomes `support_worker_commit`.
- **Sinks that commit in the parent do so on a dedicated writer thread**, so writing no longer
  blocks the dispatch loop.
- **The dispatch loop keeps a bounded window of chunks in flight** rather than draining each
  navigator batch to empty before generating the next. Point generation, compute and output overlap
  continuously, so a small `--batch-size` no longer idles the worker pool. Chunk size is still
  derived from `batch_size` and `chunks_per_worker` keeps its meaning, so existing configurations
  are unaffected.

### Removed

- **`Order.id`.** An order describes what to compute; the identity of a *run* of it belongs to
  whichever sink persists that run. Resumption is now `--order-id` / `resume_id` (above). An `id`
  key in an order file is **rejected** rather than ignored, since silently dropping it would change
  an existing file's meaning. No migration: `orders.id` was always the authority.
- **`order.id` from the canonical EQL `run_metadata` preset** and from spec §10.3. `order.id` no
  longer compiles and `{splat: order}` no longer includes it. This is a breaking preset change; use
  `id_columns` instead.
- **`vs_point.@index` support in the `csv` sink**, now **rejected** at construction with a pointer
  to `id_columns: [point_id]`. The sink evaluates one VS point at a time against a one-element
  `vs_points`, so the path could only ever yield `0`.
- **`variable_space.Point.order_id`**, written by every sink and read nowhere. The database column
  and its foreign key are unchanged, so no migration is needed. EQL queries selecting
  `vs_point.order_id`, and `{splat: vs}` projections that included it, must be updated.
- **The `order_id` keyword argument to `AbstractNavigator.navigate`** and the `order_id` parameter
  of `PointBuilder.generate_vs`. Nothing downstream of point generation needs the id.
- **`Eq3Settings.id` and `Eq6Settings.id`.** Both were always `None`, read nowhere, and unreachable
  from `Eq36Settings.from_dict`.

### Fixed

- **Special basis switches are now reflected in the aqueous basis species block of the EQ3 input.**
  A `kernel.basis_map` entry reached the `* Special basis switches` section, but
  `* Aqueous basis species` still named the element's original strict basis species.
- **A failing point no longer discards its chunk.** A query-evaluation error in `CsvSink` used to
  propagate out, losing the rows of every healthy point in the batch and skipping the sidecar
  flush. It is now recorded on that point's outcome.
- **`OutputParser3` tolerates EQ3 output files that omit the hypothetical solid solutions and
  fugacities sections.** The two are optional but always appear together, hypothetical solid
  solutions first, so the parser probes for the leading section and skips both when it is absent
  rather than raising a `PARSER_ERROR`.

## [v0.20.0] - 2026-07-13

### Added

- **eleanor.kernel.eq36.Eq36Settings.filter** allows the user to provide an EQL query with a limited
  set of conditions for filtering out generated `equilibrium_space.Point`s, e.g. with some specific
  aqueous species present below some limit.
- **`--[no-]indexes` / `--[no-]fks` / `--[no-]checks` flags** on `eleanor postgres bulkload
  drop/recreate` give granular control over which object classes are dropped and recreated around a
  bulk-load window (all on by default). `recreate` is now idempotent per class — it skips CHECK/FK
  constraints that are already present — so an asymmetric drop/recreate is safe rather than an
  error.

### Changed

- **Widened the `equilibrium_*` identity primary keys from `INTEGER` to `BIGINT`.** The
  per-equilibrium-point tables accumulate one row per species/solid/gas/reactant per point, so
  their `int4` identity range was the first thing to overflow on large runs. The foreign-key columns
  that store these ids (`equilibrium_space_id`, `equilibrium_solid_solution_id`) are widened to
  match.
- **Curated the PostgreSQL indexes.** The existing set of indexes didn't achieve the query
  performance we hoped for out of the box and ultimately just bloated the on-disc storage footprint.
  We spent some time profiling known, real-world queries and tried to balance the performance
  against storage size. These will probably be further refined in the future.
- **`eleanor postgres bulkload recreate` now packs rebuilt B-tree indexes at `fillfactor = 100`.**
  A recreate is a one-shot bulk build over write-once data, so the B-tree default of 90 -- which
  reserves ~10% of each page for in-place inserts that never happen -- only wasted disk. GIN/BRIN
  indexes are unaffected.
- **Renamed the bulk-load helpers** `drop_indexes` / `recreate_indexes` to `drop_bulk_load_objects`
  / `recreate_bulk_load_objects` (in `eleanor.output.postgres.persistence.schema` and its
  `repositories` wrappers). The new names reflect that they act on secondary indexes *and*
  FK / CHECK
  constraints. Update any code importing the old names.

### Fixed

- **Write error messages** from the `Runner` to the `PostgresSink` output. The `Runner` was
  overwriting the `Point.exception` property as `None` and the `PostgresSink` was drawing
  the error message from there. Instead the error message now comes from the `ComputeResult.error`
  property.

## [v0.19.0] - 2026-06-12

### Added

- **CHANGELOG.md** - this changelog
- **Pull request template** - a template for pull requests
- **Issue templates** - bug report and feature request templates
- **CONTRIBUTING.md** - guidelines for contributing to this project
- **CODE_OF_CONDUCT.md** - the Contributor Covenant Code of Conduct
- **Eleanor Query Language (EQL)** - a typed, consumer-agnostic query language for filtering and
  projecting simulation results; usable by any output sink (Postgres, CSV, memory, etc.) or
  navigator feedback logic.
- **Database migration system** - `eleanor postgres migrate` applies versioned schema migrations;
  migrations are applied automatically on each run.
- **CSV, Memory, and Null output sinks** - `csv`, `memory`, and `null` sink types are now built
  in alongside the existing `postgres` sink.
- **`eleanor doctor`** - new subcommand that prints install and plugin diagnostics.
- **`eleanor gen config|order`** - new subcommand that emits starter config and order templates in
  YAML, TOML, or JSON.
- **`eleanor postgres` subcommands** - `bulkload drop/recreate`, `schema verify/scratch`, and
  `migrate` are now grouped under `eleanor postgres`.
- **`--null-sink` flag** - bypasses configured output and discards all writes without editing the
  config file.
- **`--max-nav-attempts` flag** - controls how many times a navigator will retry a point before
  giving up.
- **`--(no-)bulk-load` flag** - enables/disables Postgres bulk-load mode (drops secondary
  indexes/constraints during ingestion and recreates them at finalize) for a single run.
- **`ELEANOR_EQ36_DATA1_DIR` environment variable** - allows the EQ3/6 data directory to be set
  without a config file.
- **Multiple tags per order** - an order can now carry more than one tag; tags are stored as a
  JSON array.
- **`--order-id` flag** - resumes or extends an existing order row in the database.
- **Navigator-owned batching** - navigators now control their own batch sizing; the
  `--max-nav-attempts` flag wires into the retry logic.
- **`LinearConstraint`** - a new built-in constraint type.
- **Simulation and output progress bars** - separate tqdm bars track kernel execution and output
  writes independently.
- **Plugin versioning** - plugins declare a version; Eleanor validates compatibility at load time.
- **Entry-point plugin registration** - executors, kernels, navigators, output sinks, and CLI
  commands are registered via `pyproject.toml` entry points rather than hard-coded imports.
- **`Kernel.get_molar_mass` and `Kernel.get_atomic_weight`** - new kernel interface methods
  allowing plugins to expose molar masses and atomic weights.
- **`Order.volume`** property and **`water_mass`** order field.
- **Graceful SIGINT/SIGTERM shutdown** - Eleanor flushes in-flight results and exits cleanly on
  interrupt.
- **`CombinedReactant`** - new reactant type with optional fraction-proportional rate support,
  replacing `GlassReactants`.
- **`min_log_activity` / `min_log_molality` / `write_unformed` settings** for the Postgres sink.
- **`error` column** in the `variable_space` table - stores exception information for failed
  simulation points.
- **Database indices** - a comprehensive set of indices added to the Postgres schema to speed up
  common queries.
- **`EleanorWarning`** - base class for non-fatal warnings raised during a run.
- Backtraces are now always printed in `eleanor run` when an error occurs.
- Reactant fractions can now be `ValueParameter` instances.
- Reactant fraction sums that are within floating-point tolerance of 1.0 are now accepted.
- `@config_options` decorator is now parameterizable with `required`.

### Changed

- **All `*Exception` classes renamed to `*Error`** to align with Python naming conventions (e.g.
  `EleanorException` → `EleanorError`, `Eq36Exception` → `Eq36Error`).
- **Postgres sink reimplemented with psycopg3** - replaces the previous psycopg2-based
  implementation; one outer transaction per batch, one savepoint per variable-space point.
- **`Sailor` renamed to `Runner`**; **`Boatswain` renamed to `PointBuilder`**.
- **Eleanor is now an optional context manager** - resources (executor, progress manager, output
  sink) are reused across multiple `run` calls inside a `with` block; single-shot usage works
  without one.
- **CLI transitioned to Click** - all commands and flags now use Click; shell completion is
  available via `_ELEANOR_COMPLETE`.
- **Plugin system refactored to use Python entry points** - all built-in and third-party plugins
  register via `project.entry-points` in `pyproject.toml`.
- `ConstraintConfig`, `NavigatorConfig`, and `OutputConfig` each moved to dedicated modules within
  their respective subsystems.
- `Config` refactored; per-subsystem config classes are now loaded independently.
- **Reactant dataclasses are now replaceable** via `dataclasses.replace`.
- **All `Eleanor.__init__` arguments are now keyword-only.**
- `data1_dir` now accepts `str | Path` (previously required `str`).
- Obscure equilibrium-space scalar properties moved from top-level columns into a
  `custom_properties` JSONB column.
- Transitioned to `np.float64` throughout the kernel layer.
- scipy imports are now deferred to improve startup time.
- **Executor lifecycle is now caller-owned** - Eleanor no longer manages executor teardown when an
  executor is passed in at construction time.
- Stoichiometric ionic asymmetry is now stored in place of `log_activity` / `log_molality` values.
- Switched to absolute imports throughout the codebase.
- `TypedDict`s at interface boundaries replaced with typed `**kwargs` (`Unpack`).
- `load_executor`, `load_navigator`, and `load_output_sink` interfaces redesigned for consistency.
- `Eleanor.run` now accepts kernel arguments directly rather than via a wrapper.
- Multiprocessing executor replaced busy-polling loop with a proper queue-draining implementation.
- `Order` and reactant construction made more flexible; programmatic construction requires fewer
  arguments.
- `Parameter.name` property retired; names are now managed at the `VariableSpace` level.

### Removed

- **Suborder feature** - suborders are no longer supported; use separate orders instead.
- **Huffer** - removed entirely.
- **`GlassReactantEmbedder`** - superseded by `CombinedReactant`.
- **Order Transformers feature** - removed entirely.
- **Success-sampling support** - removed.
- **`Parameter.type`** property.
- **`parallel` kwarg** from `Eleanor.run`.
- **Per-run executor support** - the executor is now session-scoped; pass it at construction time.
- **IDs from core dataclasses** - `id` fields moved out of `Order`, `VariableSpace`, and
  `EquilibriumSpace` dataclasses and into the output layer.
- mypy, pylsp-mypy, and maccabe removed as dev dependencies; replaced by basedpyright.

### Fixed

- Always-true condition in kernel model-type check silently accepting invalid states.
- Infinite recursion in certain kernel code paths.
- Incorrect exit code detected in runner when kernel returned a soft-exit code.
