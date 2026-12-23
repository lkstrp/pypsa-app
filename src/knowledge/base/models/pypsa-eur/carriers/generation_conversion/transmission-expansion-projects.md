---
out_of_box:
  provenance: scripts/base_network.py:_load_links_from_raw; scripts/base_network.py:_set_electrical_parameters_links_raw;
    scripts/base_network.py:_set_lines_s_nom_from_linetypes; scripts/build_transmission_projects.py:add_projects;
    scripts/build_transmission_projects.py:connect_new_lines; scripts/add_transmission_projects_and_dlr.py:attach_transmission_projects;
    scripts/build_line_rating.py:calculate_line_rating; scripts/simplify_network.py:simplify_network_to_380;
    scripts/add_electricity.py:set_transmission_costs; scripts/prepare_network.py:set_transmission_limit;
    scripts/prepare_network.py:cap_transmission_capacity
levers:
- key: electricity.transmission_limit
  effect: 'Grid growth for lines and DC links together: ''vopt''/''copt'' cost-optimal,
    ''v1.25'' caps line volume growth at 25 %, ''v1.0'' freezes today''s grid (what
    nwe-power-50 has), ''c1.25'' caps expansion cost; a [kind, factor] pair or a per-horizon
    dict also work (not under perfect foresight).'
  default: vopt
  provenance: config/config.default.yaml:transmission_limit; scripts/prepare_network.py:set_transmission_limit
- key: transmission_projects.enable
  effect: Master switch for the planned-project overlay (TYNDP 2020, German NEP, manual
    list) added onto the base grid.
  default: 'true'
  provenance: config/config.default.yaml:transmission_projects; rules/build_electricity.smk:add_transmission_projects_and_dlr
- key: transmission_projects.include
  effect: Which catalogues are read, keys tyndp2020, nep and manual (the folder for
    user projects); no other name passes config validation.
  default: '{tyndp2020: true, nep: true, manual: true}'
  provenance: config/config.default.yaml:transmission_projects; scripts/build_transmission_projects.py:get_project_files
- key: transmission_projects.status
  effect: 'Permitting-status filter on the project_status column: a list for all catalogues
    or a dict keyed by catalogue; values under_construction, in_permitting, confirmed,
    planned_not_yet_permitted, under_consideration (and any status a user row carries).'
  default: '[under_construction, in_permitting, confirmed]'
  provenance: config/config.default.yaml:transmission_projects; scripts/build_transmission_projects.py:add_projects
- key: transmission_projects.skip
  effect: File kinds ignored in every catalogue folder (new_lines, new_links, upgraded_lines,
    upgraded_links); the default adds only new branches.
  default: '[upgraded_lines, upgraded_links]'
  provenance: config/config.default.yaml:transmission_projects; scripts/build_transmission_projects.py:get_project_files
- key: transmission_projects.new_link_capacity
  effect: '''zero'': project links enter at p_nom 0, built only if worthwhile and only
    when the grid may grow; ''keep'': they enter at the file''s p_nom. Applies to every
    included project link; project lines always enter at their rating.'
  default: zero
  provenance: config/config.default.yaml:new_link_capacity; scripts/build_transmission_projects.py:new_link_capacity
- key: lines.s_max_pu
  effect: Share of each line's rating usable in the optimisation, one value for all
    lines (a stand-in for N-1 security); multiplied into the dynamic rating too.
  default: '0.7'
  provenance: config/config.default.yaml:s_max_pu; scripts/prepare_network.py:cap_transmission_capacity
- key: lines.s_nom_max_extension
  effect: Per-line cap on growth, s_nom_max = s_nom + this (MW).
  default: '20000'
  provenance: config/config.default.yaml:s_nom_max_extension; scripts/prepare_network.py:cap_transmission_capacity
- key: links.p_nom_max_extension
  effect: Per-link cap on DC growth, p_nom_max = p_nom + this (MW).
  default: '30000'
  provenance: config/config.default.yaml:p_nom_max_extension; scripts/prepare_network.py:cap_transmission_capacity
- key: links.p_max_pu
  effect: Per-unit flow bound on every DC link of the base grid; p_min_pu defaults to
    its negative (both ways). Base-grid links only, not project links.
  default: '1.0'
  provenance: config/config.default.yaml:p_max_pu; scripts/base_network.py:_set_electrical_parameters_links_raw
- key: links.p_min_pu
  effect: Lower per-unit flow bound of base-grid DC links.
  default: '-1.0'
  provenance: config/config.default.yaml:p_min_pu; scripts/base_network.py:_set_electrical_parameters_links_raw
- key: lines.under_construction
  effect: 'Base-grid lines flagged under construction: keep (full capacity), zero, remove.'
  default: keep
  provenance: config/config.default.yaml:under_construction; scripts/base_network.py:_adjust_capacities_of_under_construction_branches
- key: lines.dynamic_line_rating
  effect: 'Weather-driven ratings of base-grid overhead lines: activate, cutout, correction_factor,
    max_voltage_difference, max_line_rating.'
  default: '{activate: false, cutout: default, correction_factor: 0.95, max_voltage_difference:
    false, max_line_rating: false}'
  provenance: config/config.default.yaml:dynamic_line_rating; scripts/add_transmission_projects_and_dlr.py:attach_line_rating
- key: solving.options.transmission_losses
  effect: Piecewise segments for line losses in the solve (0 = lossless). Use the integer
    form; the dict form is merged with the default dict and its tolerance keys fail
    with tangents.
  default: '2'
  provenance: config/config.default.yaml:transmission_losses; scripts/solve_network.py:collect_kwargs
- key: solving.options.skip_iterations
  effect: false updates line impedances between solves when lines grow (iterative expansion);
    true (default) solves once.
  default: 'true'
  provenance: config/config.default.yaml:skip_iterations; scripts/solve_network.py:optimize_transmission_expansion_iteratively
- key: solving.options.post_discretization
  effect: Iterative mode only, rounds grown lines and links to unit sizes.
  default: '{enable: false, line_unit_size: 1700, link_unit_size: {DC: 2000}, ...}'
  provenance: config/config.default.yaml:post_discretization; scripts/solve_network.py:collect_kwargs
- key: electricity.base_network
  effect: 'Base grid: osm (default), tyndp (the TYNDP reference grid), entsoegridkit
    (deprecated).'
  default: osm
  provenance: config/config.default.yaml:base_network; scripts/base_network.py:base_network
- key: electricity.voltages
  effect: AC voltage window of the base grid, collapsed onto one 380 kV layer afterwards.
  default: '[220., 300., 330., 380., 400., 500., 750.]'
  provenance: config/config.default.yaml:voltages; scripts/base_network.py:_load_buses
- key: electricity.autarky
  effect: 'enable true removes cross-border lines and links (by_country: true) or all
    of them (by_country: false).'
  default: '{enable: false, by_country: false}'
  provenance: config/config.default.yaml:autarky; scripts/solve_network.py:enforce_autarky
- key: costs.overwrites
  effect: Overrides the line and link cost rows, for every branch alike.
  default: '{}'
  provenance: config/config.default.yaml:overwrites; scripts/process_cost_data.py:overwrite_costs
- key: sector.transmission_efficiency
  effect: Sector runs only; DC links are lossless in a power-only run.
  default: 'DC: {efficiency_static: 0.98, efficiency_per_1000km: 0.977}'
  provenance: config/config.default.yaml:transmission_efficiency; scripts/prepare_sector_network.py:lossy_bidirectional_links
boundary:
# --- one asset: add or take out ---
- variant: add one user interconnector to a power-only run, carrying power both ways
  how: edit
  edit:
  - file: scripts/add_electricity.py
    place: set_transmission_costs
  note: 'Built on nwe-power-50 (2026-12-19, the compose step only, no solve; USER_DE_GB,
    1.4 GW Wilhelmshaven to Isle of Grain). One edit, no config change. (1) Find the
    two region buses: the region of resources/<run>/onshore_regions.geojson that contains
    each landing point; its name is the bus (at 50 regions Wilhelmshaven 8.11, 53.53
    is DE1 5AC and Isle of Grain 0.71, 51.45 is GB0 1AC). (2) In main(), on the line
    before set_transmission_costs(, assert that both buses are in n.buses.index, then
    n.add("Link", "USER_<FROM>_<TO>", bus0=<bus>, bus1=<bus>, carrier="DC", p_nom=<MW>,
    p_min_pu=-1.0, length=<km>, underwater_fraction=<0 to 1>). p_min_pu -1 lets the
    cable carry power both ways, as every base-grid DC link does. length is the cable
    route in km (without a figure from the user: the straight line between the landing
    points times 1.25) and underwater_fraction the share of it at sea; where they are
    your estimates, name them in the answer. The step that follows derives the capital
    cost from length and underwater share (297 kEUR/MW/a for 650 km with 0.9 at sea),
    and the frozen-grid limit (lv_limit) counts the new link in. Nothing else in the
    network changes. The capacity is fixed at p_nom. A cable that enters operation after
    the modelled year is not part of that year: add nothing and say so. Region bus names
    belong to one resolution: with another number of regions look them up again'
- variant: add user projects by coordinates before the grid is clustered (several
    at once, or to hold at any resolution)
  how: edit
  edit:
  - file: data/transmission_projects/manual/new_links.csv
  - file: scripts/build_transmission_projects.py
    place: new_links_df["carrier"] = "DC"
  config:
    transmission_projects.enable: true
    transmission_projects.include: {tyndp2020: false, nep: false, manual: true}
    transmission_projects.status: [user_added]
    transmission_projects.skip: [upgraded_lines, upgraded_links, new_lines]
    transmission_projects.new_link_capacity: keep
  note: 'Tested on nwe-power-50 (2026-12-08, a full run of USER_DE_GB). For one cable
    on a fixed resolution take the entry above: this route rebuilds the grid from the
    base network and can move it. Make both edits and the whole config block, always.
    (1) Append one row per project to new_links.csv, columns as the file has them: an
    id of your own, endpoint names, length in km, p_nom in MW, project_status user_added
    (no shipped row has it, so only the user''s rows pass the filter), build_year no
    later than the run''s year, x0 y0 x1 y1 as lon/lat; endpoints snap to the nearest
    bus within 0.4 degrees. (2) In the __main__ block, right after new_links_df["carrier"]
    = "DC", add new_links_df["p_min_pu"] = -1.0: project links are one-way in a power-only
    run otherwise. The landing point decides whether the rest of the grid stays as it
    is: an endpoint that snaps to a dead-end substation keeps that stub through simplification,
    the region''s centre moves and its AC lines change length and reactance (seen 2026-12-09:
    x0 8.15, y0 53.53 moved DE1 5AC by 4 km and four lines by up to 2.7 %). After the
    build, compare buses x, y and lines length, x, r, s_nom with the reference''s composed
    network. The row''s length is not kept: clustering sets the straight line between
    the two region centres, and the cost follows that length'
- variant: add one user AC line between two regions
  how: edit
  edit:
  - file: scripts/add_electricity.py
    place: set_transmission_costs
  note: 'Built on nwe-power-50 (2026-12-20, the compose step only, no solve; a double
    circuit Wahle to Mecklar between DE1 1AC and DE1 8AC). The clustered grid holds
    one aggregated line per pair of neighbouring regions, so a single real line cannot
    appear on its own route: it is added as a parallel line between the two region buses,
    and the answer must say that it strengthens the corridor between the two regions
    and that its route inside them is not modelled. Find the two region buses as in
    the interconnector entry. In main(), on the line before set_transmission_costs(,
    assert that both buses exist, then n.add("Line", "USER_<FROM>_<TO>", bus0=<bus>,
    bus1=<bus>, type="Al/St 240/40 4-bundle 380.0", num_parallel=<circuits>, length=<km>,
    s_nom=np.sqrt(3) * n.line_types.at[<type>, "i_nom"] * <circuits> * 380.0, carrier="AC");
    one 380 kV circuit is 1,698 MW. The steps that follow derive the cost from the length
    and apply the loading margin (s_max_pu) as for every line. Existing lines are renamed
    by clustering: check the summed s_nom between the two regions, never an existing
    line by name'
- variant: add an AC line whose two ends lie in the same region
  how: out_of_reach
  nearest: a higher spatial resolution (clustering.cluster_network.n_clusters, or clustering.focus_weights
    for one country), so that the two ends fall into different regions; that is a rebuild
    from the start
  note: 'A region is one bus, so a line inside it connects nothing and changes nothing.
    Change nothing, say so, and offer the higher resolution'
- variant: remove one specific unwanted project
  how: edit
  edit:
  - file: data/transmission_projects/tyndp2020/new_links.csv
  note: 'No per-project switch: delete its row in data/transmission_projects/<set>/new_links.csv
    (a link) or new_lines.csv (a line), or tighten the status filter so it drops out.
    The same id can name a different project in each file: edit only the one meant.
    A link keeps its id into the composed network (plus a "-reversed" twin in sector
    runs); only a link removal can be checked by name (assert project-link-absent)'
- variant: take one existing cross-border link out of the run (an outage for the whole
    year)
  how: edit
  edit:
  - file: scripts/prepare_network.py
    place: cap_transmission_capacity
  note: 'Tested on nwe-power-50 (2026-12-09, a 2 GW link between France and Great Britain
    out): that link to 0, the other links unchanged; system cost 40.8 to 41.3 bn EUR/a,
    FR price 44.7 to 43.7 EUR/MWh, GB 56.8 to 57.5. Base-grid DC links keep their OSM id
    through clustering: read n.links of the reference and find the link by its two ends
    and its capacity (more than one link can join the same two regions).
    In main(), right after the cap_transmission_capacity(...) call, add n.links.loc[["<id>"],
    ["p_nom", "p_nom_min", "p_nom_max"]] = 0.0. A sector run splits each DC link into
    <id> and <id>-reversed: set both. AC lines are renamed by clustering: an AC corridor
    outage has no route by name (method component-outage)'
# --- the planned projects ---
- variant: include the planned projects by status, links carrying power both ways
  how: edit
  edit:
  - file: scripts/build_transmission_projects.py
    place: new_links_df["carrier"] = "DC"
  config:
    transmission_projects.enable: true
    transmission_projects.include: {tyndp2020: true, nep: true, manual: false}
    transmission_projects.status: {tyndp2020: [under_construction, in_permitting, confirmed],
      nep: [in_permitting]}
    transmission_projects.skip: [upgraded_lines, upgraded_links]
    transmission_projects.new_link_capacity: keep
  note: 'Tested on nwe-power-50 (2026-12-09): 10 project links (17.1 GW, all two-way)
    and 10 lines enter; system cost 40.8 to 38.6 bn EUR/a. The status is per catalogue
    because the builder ignores build_year: NEP''s confirmed links are dated 2032 to
    2037, and with confirmed for NEP 9 of them (18 GW) entered the 2030 run. A link
    enters at its rated size (keep), since a zero-size candidate cannot grow on the
    fixed grid (v1.0). The edit is the two-way fix of the user link; without it every
    project link is one-way. Cite the config keys'
- variant: also admit less mature projects (planned / under consideration)
  how: config
  config:
    transmission_projects.status: [under_construction, in_permitting, confirmed, planned_not_yet_permitted,
      under_consideration]
  note: with the planned-projects entry above (its edit too); a dict keyed by catalogue
    sets a different filter per catalogue
- variant: include corridor upgrades (replacing existing branches)
  how: config
  config:
    transmission_projects.skip: []
  note: with the planned-projects entry; an upgrade adds the new branch and decommissions
    the one it replaces
- variant: planned project links as candidates the model may build
  how: config
  config:
    transmission_projects.new_link_capacity: zero
    electricity.transmission_limit: vopt
  note: 'zero-size candidates need a grid that may grow: with v1.0 they stay at zero.
    vopt also lets every existing line and link grow'
- variant: project-specific capital costs
  how: edit
  edit:
  - file: scripts/add_electricity.py
    place: set_transmission_costs
  note: 'costs are set by length for all lines and links alike, the clustered length,
    not the row''s; a per-project cost is an edit at the end of set_transmission_costs.
    For a user link on a 600 km sea route: n.links.at["<id>", "capital_cost"] = 600
    * <HVDC submarine capital_cost> + <HVDC inverter pair capital_cost>; read both
    from costs.at[...] above the line "costs = (", which reuses the name for the result
    (composed network of 2026-12-09: 250.8 kEUR/MW/a)'
# --- letting the grid grow ---
- variant: let the grid grow by a set share
  how: config
  config:
    electricity.transmission_limit: v<factor>
  note: 'Tested on nwe-power-50 (2026-12-09) with v1.25: every line extendable; the
    solve used 8 % more line volume of the allowed 25 %, system cost 40.8 to 37.3 bn
    EUR/a. e.g. v1.25 for up to 25 % more line volume (length times capacity, AC and DC
    together) than today; c<factor> caps the expansion cost instead; vopt is unbounded
    cost-optimal growth; v1.0 is the fixed grid of nwe-power-50. Every line and DC link
    becomes extendable from its present size'
- variant: freeze only DC while AC grows, or the reverse
  how: edit
  edit:
  - file: scripts/prepare_network.py
    place: set_transmission_limit
  note: transmission_limit acts on AC and DC together; fix p_nom_max = p_nom for one
    carrier after cap_transmission_capacity
- variant: per-line growth caps
  how: config
  config:
    lines.s_nom_max_extension: <MW>
    links.p_nom_max_extension: <MW>
  note: uniform for all lines (links); one line's cap is an edit after cap_transmission_capacity
- variant: discrete line and cable sizes
  how: config
  config:
    solving.options.skip_iterations: false
    solving.options.post_discretization.enable: true
  note: a rounding heuristic after iterative solves, not integer optimisation
- variant: country self-sufficiency, no cross-border exchange
  how: config
  config:
    electricity.autarky.enable: true
    electricity.autarky.by_country: true
# --- ratings and losses ---
- variant: change the share of line ratings usable (N-1 margin)
  how: config
  config:
    lines.s_max_pu: <share>
  note: 'Tested on nwe-power-50 (2026-12-09, 0.6): cost 40.8 to 41.7 bn EUR/a, DE price
    +1.7 EUR/MWh. One value for every line (default 0.7)'
- variant: weather-driven dynamic line rating
  how: config
  config:
    lines.dynamic_line_rating.activate: true
  note: Rates overhead lines from the weather cutout, times correction_factor 0.95
    and lines.s_max_pu; cap with max_line_rating
- variant: line losses
  how: config
  config:
    solving.options.transmission_losses: <segments>
  note: 'nwe-power-50 uses 2 (tangents). Integer only: the dict form fails'
- variant: DC link losses in a power-only run
  how: edit
  edit:
  - file: scripts/base_network.py
    place: _set_electrical_parameters_links_raw
  note: no config; a link efficiency below 1 needs the one-way pair split that sector
    runs make
- variant: the TYNDP reference grid as base topology
  how: config
  config:
    electricity.base_network: tyndp
  note: rebuilds the whole grid chain; not tested on nwe-power-50
- variant: the 110-150 kV level
  how: config
  config:
    electricity.voltages: [110., 150., 220., 300., 330., 380., 400., 500., 750.]
  note: only where the base data carries those voltages; still collapsed to one 380
    kV layer
- variant: a UHV DC corridor (800 kV and more)
  how: edit
  edit:
  - file: data/transmission_projects/manual/new_links.csv
  note: the user-link entry with the corridor's p_nom; DC capacity comes from data,
    so no voltage class is needed. Costs stay generic HVDC (costs.overwrites changes
    them for all links)
- variant: per-link time-varying availability (NTC profiles)
  how: edit
  edit:
  - file: scripts/prepare_network.py
    place: cap_transmission_capacity
  note: links.p_max_pu is one value; a series per link is written into n.links_t.p_max_pu
    by an edit
# --- not here ---
- variant: N-1 security-constrained flow
  how: out_of_reach
  nearest: lines.s_max_pu (one static margin) on this card
  note: no contingency machinery
- variant: phase-shifting transformers, FACTS, reactive power
  how: out_of_reach
  nearest: the dynamic line rating entry on this card
  note: no controllable impedance or reactive power in the linear flow
- variant: converter stations, LCC or VSC, bipole outages
  how: out_of_reach
  nearest: the user-link entry with the corridor's p_nom
  note: converters are folded away in simplify_network
where:
- change: base grid import, line types, ratings, voltage window
  anchor: scripts/base_network.py::base_network / _set_lines_s_nom_from_linetypes /
    _load_links_from_raw (rule base_network)
  provenance: scripts/base_network.py:base_network; scripts/base_network.py:_load_links_from_raw
- change: project parsing, status filter, bus snapping, duplicates, upgrades
  anchor: scripts/build_transmission_projects.py::add_projects / connect_new_lines /
    find_closest_lines (rule build_transmission_projects)
  provenance: scripts/build_transmission_projects.py:add_projects; scripts/build_transmission_projects.py:connect_new_lines
- change: projects and line ratings attached to the base grid
  anchor: scripts/add_transmission_projects_and_dlr.py::attach_transmission_projects
    / attach_line_rating (-> base_extended.nc)
  provenance: scripts/add_transmission_projects_and_dlr.py:attach_transmission_projects;
    scripts/add_transmission_projects_and_dlr.py:attach_line_rating
- change: 380 kV collapse, converter removal, DC corridor folding
  anchor: scripts/simplify_network.py::simplify_network_to_380 / remove_converters /
    simplify_links
  provenance: scripts/simplify_network.py:simplify_network_to_380; scripts/simplify_network.py:remove_converters
- change: line and link costs
  anchor: scripts/add_electricity.py::set_transmission_costs
  provenance: scripts/add_electricity.py:set_transmission_costs
- change: growth limit, extendability, rating share, per-branch caps
  anchor: scripts/prepare_network.py::set_transmission_limit / cap_transmission_capacity
    (inside compose_network)
  provenance: scripts/prepare_network.py:set_transmission_limit; scripts/prepare_network.py:cap_transmission_capacity
- change: losses, iterations, discretisation, autarky in the solve
  anchor: scripts/solve_network.py::collect_kwargs / enforce_autarky
  provenance: scripts/solve_network.py:collect_kwargs; scripts/solve_network.py:enforce_autarky
- change: vintages through clustering and myopic retirement
  anchor: scripts/cluster_network.py (custom_line_groupers build_year); scripts/add_brownfield.py
  provenance: scripts/cluster_network.py:custom_line_groupers; scripts/add_brownfield.py:build_year
asserts:
- name: project-link-absent
  variant: remove one specific unwanted project
  check: not n.links.index.isin(['<project id>', '<project id>-reversed']).any()
  stage: prepared
  note: 'put the project id in place of <project id>, e.g. TYNDP2020_32; true when
    neither the link nor its twin is in the composed network, false on a run that
    kept the project'
- name: user-link-present
  variant: add one user interconnector to a power-only run, carrying power both ways
  check: n.links.at['<id>', 'p_nom'] == <p_nom>
  stage: prepared
  note: put the link's name and its MW in place, e.g. n.links.at['USER_DE_GB', 'p_nom']
    == 1400; raises (so fails) on the reference, which has no such link
- name: project-link-two-way
  variant: add one user interconnector to a power-only run, carrying power both ways
  check: n.links.at['<id>', 'p_min_pu'] == -1
  stage: prepared
  note: on the same link name
- name: existing-link-out
  variant: take one existing cross-border link out of the run (an outage for the whole
    year)
  check: n.links.at['<id>', 'p_nom'] == 0
  stage: prepared
  note: the id as read from n.links of the reference, where the link has its capacity
data_dependencies:
- input: prebuilt OSM grid (buses, lines, links, converters, transformers)
  required_for: the base grid
  availability: 'retrieved by the workflow (data.osm.source: archive)'
- input: data/transmission_projects/{tyndp2020,nep,manual}/*.csv and template/
  required_for: planned and user projects
  availability: exists in the repo; manual rows are the user's to add
- input: cost rows 'HVAC overhead', 'HVDC overhead', 'HVDC submarine', 'HVDC inverter
    pair'
  required_for: line and link costing
  availability: exists by default (technology-data)
- input: atlite cutout covering the snapshots
  required_for: dynamic line rating
  availability: retrieved by the workflow
- input: offshore_shapes.geojson (rule build_shapes)
  required_for: underwater share of links, offshore project buses
  availability: built by the standard workflow
---

## Approach

The grid is the base network (OpenStreetMap by default) collapsed onto one 380 kV layer and clustered to the run's regions; AC lines get a rating from their line type, DC links their capacity from the data (base-grid links run both ways, links.p_min_pu -1). nwe-power-50 has 91 AC lines and 14 DC links between its 50 regions, a fixed grid (transmission_limit v1.0) and no planned project (transmission_projects.enable false); its DC links keep their OSM ids and are found in n.links by their two ends and their capacity (three join FR and GB, two of them between the same two regions; the others link GB with NL, BE, DK and IE, DK with DE and NL, and BE with DE). There is no direct DE-GB link.

Planned projects come from CSV catalogues under data/transmission_projects/ (TYNDP 2020, German NEP, a manual list), filtered by permitting status, snapped to the nearest bus and added before simplification (a project on a dead-end substation keeps that stub and shifts its region: the by-coordinates entry above). Project links enter at zero size unless new_link_capacity is keep, and in a power-only run they carry power one way only: the two-way fix is one line in build_transmission_projects.py (entries above). Project lines always enter at their rating.

Growth is one key for lines and links together (transmission_limit). Ratings are static (lines.s_max_pu 0.7) unless dynamic rating is on. More capacity on an existing AC line is one of two different changes: more circuits (num_parallel and s_nom rise together and the reactance x and resistance r fall in proportion, so flows shift onto the line), or a higher rating of the same circuits (s_nom or its usable share rises, x and r stay). A request for a fixed amount of more capacity that says neither ("double it", "1 GW more") leaves the two open: ask which is meant. Capacity the model sizes itself (s_nom_extendable up to s_nom_max) is neither: the solve keeps x and r as built (solving.options.skip_iterations true by default), so there is nothing to ask. An outage for part of the year, of a link or of an AC line, has one form: its usable share at zero over those hours (a series in n.links_t.p_max_pu and p_min_pu, or in n.lines_t.s_max_pu). The grid is not switched within a year: the loop equations are built once, from every line that is active, so a line at zero still counts in each loop it closes and the other lines of that loop carry flow as if it were in place and unloaded. Where the line is the only AC tie between two parts of the grid there is no loop and the zero is exact. This is the form to use, without asking; the answer says whether the line closes a loop. Line losses are piecewise linear; DC links are lossless in a power-only run.

## Mechanism

base_network -> build_transmission_projects (status filter) -> add_transmission_projects_and_dlr -> simplify_network (380 kV) -> cluster_network (lines renamed, links keep ids) -> compose_network (set_transmission_costs; prepare_network: set_transmission_limit, cap_transmission_capacity, adjustments) -> solve_network (losses, autarky, iterations).

## Not covered

The security, control and converter questions are the out-of-reach entries above. No per-project or per-line config switch: one project or line is a data or script edit, and a route outside the data comes in as a user project. Dynamic rating follows straight lines between buses with fixed conductor values and skips project lines. AC lines lose their names at clustering, so a single AC line cannot be named in a check.
