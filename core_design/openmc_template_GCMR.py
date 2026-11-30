# Copyright 2025, Battelle Energy Alliance, LLC, ALL RIGHTS RESERVED
# Importing libraries
import numpy as np
import openmc
from core_design.utils import (
    calculate_gcmr_fuel_compact_count,
    create_universe_plot,
    create_cells,
    cyclic_rotation,
    flatten_list,
    cylinder_volume,
    gcmr_drum_absorber_plane_coefficient,
    sphere_volume,
    validate_gcmr_shutdown_rod_layout,
)
from core_design.openmc_materials_database import collect_materials_data
from core_design.shielding_tallies import add_dynamic_shielding_tallies

"""
An OpenMC function that accepts an instance of "parameters"
and generates the necessary XML files.
"""


def _load_depleted_fuel_override(params):
    """Load the operating depleted UCO composition for a static case."""
    materials_xml = params.get('_Depleted Fuel Materials XML')
    if not materials_xml:
        return None

    if '_Operating Fuel Material ID' not in params:
        raise ValueError(
            "Static lifecycle calculation is missing the operating fuel "
            "material ID. Run the operating depletion before static cases."
        )

    operating_fuel_id = int(params['_Operating Fuel Material ID'])
    depleted_materials = openmc.Materials.from_xml(materials_xml)
    matches = [
        material
        for material in depleted_materials
        if material.id == operating_fuel_id
    ]
    if len(matches) != 1:
        raise ValueError(
            f"Expected one depleted fuel material with ID "
            f"{operating_fuel_id}, but found {len(matches)} in "
            f"{materials_xml}."
        )

    depleted_fuel = matches[0]
    depleted_fuel.temperature = params['Common Temperature']
    return depleted_fuel

def build_openmc_model_GCMR(params):

    params.setdefault('Shutdown Margin Calc', False)
    params.setdefault('Isothermal Temperature Coefficients', False)
    params.setdefault('Cold Shutdown Temperature', 300)
    params.setdefault('TRISO Packing Seed', 1)

    # **************************************************************************************************************************
    #                                                Sec. 0 : Helper Functions
    # **************************************************************************************************************************
    def create_fuel_pin_regions_TRISO(params):
        # Read what the user specified for the dimensions of the fuel pin
        ## Fuel (these variable names need to be reviewed!)
        fuel_radii = {'kernel': params['Fuel Pin Radii'][0],
                    'buffer': params['Fuel Pin Radii'][1],
                    'layer_1': params['Fuel Pin Radii'][2],
                    'layer_2': params['Fuel Pin Radii'][3],
                    'layer_3': params['Fuel Pin Radii'][4]
        }

        # Creating surfaces
        shells = [openmc.Sphere(r=r) for r in fuel_radii.values()]


        region = {'kernel': -shells[0],
                'buffer': +shells[0] & -shells[1],
                'layer_1': +shells[1] & -shells[2],
                'layer_2': +shells[2] & -shells[3],
                'layer_3': +shells[3] & -shells[4]
                }

        return region


    def create_TRISO_particles_lattice_universe(params, triso_universe, materials_database):
        active_fuel_top = 2
        active_fuel_bot = -2

        # Generating TRISO particle assembly in cylindrical pin cell
        active_core_maxz = openmc.ZPlane(z0 = active_fuel_top, boundary_type='reflective')
        active_core_minz = openmc.ZPlane(z0 = active_fuel_bot, boundary_type='reflective')

        compact_surf = openmc.ZCylinder(r=params['Compact Fuel Radius'])

        compact_region = -compact_surf & -active_core_maxz & +active_core_minz

        packed_shells = openmc.model.pack_spheres(
            radius=params['Fuel Pin Radii'][-1],
            region=compact_region,
            pf=params['Packing Fraction'],
            seed=int(params['TRISO Packing Seed'])
        )

        compact_triso_particles = [openmc.model.TRISO(params['Fuel Pin Radii'][-1], fill=triso_universe, center=c) for c in packed_shells]
        compact_triso_particles_number = len(compact_triso_particles)



        compact_cell = openmc.Cell(region=compact_region)

        lower_left, up_right = compact_cell.region.bounding_box
        shape = (4, 4, 4)
        pitch = (up_right - lower_left)/shape

        triso_assembly = openmc.model.create_triso_lattice(compact_triso_particles, lower_left, pitch, shape, materials_database[params['Matrix Material']])
        compact_cell.fill = triso_assembly

        outer_fuel_region = +compact_surf & -active_core_maxz & +active_core_minz
        outer_fuel_cell = openmc.Cell(fill= materials_database[params['Moderator']], region=outer_fuel_region)

        fuel_universe = openmc.Universe(cells=[compact_cell, outer_fuel_cell])
        return active_core_maxz, active_core_minz, fuel_universe, compact_triso_particles_number, compact_cell

    def create_universe_from_core_top_and_bottom_planes(radius, active_core_maxz, active_core_minz, material_inside, material_outside):
        surf = openmc.ZCylinder(r=radius)
        cell = openmc.Cell(region=-surf & -active_core_maxz & +active_core_minz, fill=material_inside)
        outside_cell = openmc.Cell(region=+surf & -active_core_maxz & +active_core_minz, fill=material_outside)
        universe = openmc.Universe(cells=[cell, outside_cell])
        return universe

    def create_multiregion_pin_universe(radii, materials, active_core_maxz, active_core_minz, outer_material):
        """
        Build a pin universe with one or more concentric cylindrical regions.
        radii     : list of cumulative outer radii (cm), innermost first
        materials : list of OpenMC material objects, same length as radii
        outer_material : material filling the region beyond the outermost radius
        """
        surfs = [openmc.ZCylinder(r=r) for r in radii]
        cells = []
        for i, (surf, mat) in enumerate(zip(surfs, materials)):
            if i == 0:
                region = -surf & -active_core_maxz & +active_core_minz
            else:
                region = +surfs[i - 1] & -surf & -active_core_maxz & +active_core_minz
            cells.append(openmc.Cell(region=region, fill=mat))
        # Region outside the outermost surface
        cells.append(openmc.Cell(region=+surfs[-1] & -active_core_maxz & +active_core_minz, fill=outer_material))
        return openmc.Universe(cells=cells)


    def create_shutdown_pin_universe(
        params,
        absorber_radius,
        clad_radius,
        rod_name,
        active_core_maxz,
        active_core_minz,
        absorber_material,
        cladding_material,
        coolant_material,
        outer_material
    ):
        """
        Movable B4C shutdown rod with SS304 cladding.

        ARO:
            B4C and cladding withdrawn together; channel contains helium.

        ARI:
            Enriched B4C and its SS304 cladding inserted together.
        """

        if absorber_radius <= 0.0:
            raise ValueError(
                f"{rod_name} absorber radius must be greater than zero."
            )
        if absorber_radius >= clad_radius:
            raise ValueError(
                f"{rod_name} absorber radius ({absorber_radius} cm) must "
                f"be smaller than its clad radius ({clad_radius} cm)."
            )

        max_radius = 0.5 * params['Lattice Pitch']

        if clad_radius >= max_radius:
            raise ValueError(
                f"{rod_name} clad radius ({clad_radius} cm) must be smaller "
                f"than half the lattice pitch ({max_radius} cm)."
            )

        absorber_surface = openmc.ZCylinder(
            r=absorber_radius,
            name=f'{rod_name}_absorber_surface'
        )
        clad_surface = openmc.ZCylinder(
            r=clad_radius,
            name=f'{rod_name}_clad_surface'
        )

        outside_region = (
            +clad_surface
            & -active_core_maxz
            & +active_core_minz
        )

        if params['Shutdown Margin Calc']:
            print(
                f">>> {rod_name}: INSERTED B4C radius = "
                f"{absorber_radius} cm, SS304 clad radius = "
                f"{clad_radius} cm"
            )
            absorber_cell = openmc.Cell(
                name=f'{rod_name}_absorber_inserted',
                fill=absorber_material,
                region=(
                    -absorber_surface
                    & -active_core_maxz
                    & +active_core_minz
                )
            )
            clad_cell = openmc.Cell(
                name=f'{rod_name}_cladding_inserted',
                fill=cladding_material,
                region=(
                    +absorber_surface
                    & -clad_surface
                    & -active_core_maxz
                    & +active_core_minz
                )
            )
            rod_cells = [absorber_cell, clad_cell]
        else:
            print(
                f">>> {rod_name}: WITHDRAWN B4C AND CLADDING; "
                f"helium channel radius = {clad_radius} cm"
            )
            rod_cells = [
                openmc.Cell(
                    name=f'{rod_name}_withdrawn_helium',
                    fill=coolant_material,
                    region=(
                        -clad_surface
                        & -active_core_maxz
                        & +active_core_minz
                    )
                )
            ]

        outer_cell = openmc.Cell(
            name=f'{rod_name}_outer_graphite',
            fill=outer_material,
            region=outside_region
        )

        return openmc.Universe(
            name=f'{rod_name}_universe',
            cells=rod_cells + [outer_cell]
        )


    def create_assembly(
        num_rings,
        lattice_pitch,
        inner_fill,
        fuel_pin,
        moderator_pin,
        shutdown_pin=None,
        shutdown_ring=None,
        number_of_shutdown_rods=0,
        outer_ring=None,
        simplified_output=True,
    ):
        # Create a hexagonal lattice for the assembly
        assembly = openmc.HexLattice()
        # Set the center of the hexagonal lattice
        assembly.center = (0., 0.)
        # Set the pitch (distance between pin centers) of the lattice
        assembly.pitch = (lattice_pitch,)
        # Define the outer universe of the lattice: the inner fill material
        assembly.outer = inner_fill
        # Set the orientation of the hexagonal lattice
        assembly.orientation = 'x'

        # Initialize the rings with the first ring containing the fuel pin
        rings = [[fuel_pin]]
        # Initialize the count of fuel cells
        fuel_cells = 1
        # Loop to create the rings of fuel pins around the center
        # for n in range(1, num_rings-1):
        #     ring_cells = 6*n
        #     rings.insert(0, [fuel_pin]*ring_cells)
        #     fuel_cells += ring_cells

        for n in range(1, num_rings - 1):
            ring_cells = 6 * n
            ring = [fuel_pin] * ring_cells

            if (
                shutdown_pin is not None
                and shutdown_ring is not None
                and n == shutdown_ring
                and number_of_shutdown_rods > 0
            ):
                if ring_cells % number_of_shutdown_rods != 0:
                    raise ValueError(
                        f"Cannot distribute {number_of_shutdown_rods} shutdown rods "
                        f"uniformly over assembly ring {n}, which contains "
                        f"{ring_cells} positions."
                    )

                spacing = ring_cells // number_of_shutdown_rods

                for rod_number in range(number_of_shutdown_rods):
                    index = rod_number * spacing
                    ring[index] = shutdown_pin

                fuel_cells += ring_cells - number_of_shutdown_rods

                print(
                    f">>> Added {number_of_shutdown_rods} shutdown positions "
                    f"to assembly ring {n}"
                )

            else:
                fuel_cells += ring_cells

            rings.insert(0, ring)

        if outer_ring:
            rings.insert(0, outer_ring)
        else:
            # Create and insert an outer ring of moderator pins
            rings.insert(0, [moderator_pin]*6*(num_rings-1))

        assembly.universes = rings

        assembly_boundary = openmc.model.hexagonal_prism(edge_length=lattice_pitch*(num_rings-1), orientation='x')

        assembly_cell = openmc.Cell(fill=assembly, region=assembly_boundary)
        assembly_universe = openmc.Universe(cells=[assembly_cell])

        if simplified_output:
            return assembly_universe
        else:
            return assembly_universe, fuel_cells



    def create_drums_universe_CGMR(params, absorber_thickness, drum_radius,
                            control_drum_absorber_material,
                            control_drum_reflector_material):

        absorber_angle = float(
            params.get('Drum Absorber Arc Degrees', 120.0)
        )
        absorber_plane_coefficient = (
            gcmr_drum_absorber_plane_coefficient(absorber_angle)
        )
        REFERENCE_ANGLE = 240  # constant that orients the drum correctly relative to the lattice geometry
        rotation_angle = 180 if params['Shutdown Margin Calc'] else 0

        cd_inner_shell = openmc.ZCylinder(r= drum_radius - absorber_thickness)
        cd_outer_shell = openmc.ZCylinder(r= drum_radius)

        # Drum Tube Radius is an explicit GCMR input validated in drums.py.
        if 'Drum Tube Radius' not in params:
            raise KeyError(
                "GCMR requires an explicit 'Drum Tube Radius'."
            )

        cd_gap_shell = openmc.ZCylinder(r= params['Drum Tube Radius'] )

        cutting_plane_1 = openmc.Plane(
            a=1, b=absorber_plane_coefficient
        )
        cutting_plane_2 = openmc.Plane(
            a=1, b=-absorber_plane_coefficient
        )

        drum_absorber = +cd_inner_shell & -cd_outer_shell & -cutting_plane_1 & -cutting_plane_2
        drum_reflector = -cd_outer_shell & ~drum_absorber
        drum_gap_hs = +cd_outer_shell & - cd_gap_shell
        drum_outside = +cd_gap_shell

        drum_absorber = openmc.Cell(name='drum_absorber', fill= control_drum_absorber_material, region=drum_absorber)
        drum_reflector = openmc.Cell(name='drum_reflector', fill= control_drum_reflector_material, region=drum_reflector)
        drum_gap = openmc.Cell(name='drum_gap', region=drum_gap_hs)
        drum_exterior = openmc.Cell(name='drum_outside', fill= control_drum_reflector_material, region=drum_outside)

        drum_reference = openmc.Universe(cells=(drum_reflector, drum_absorber, drum_gap, drum_exterior))


        drum_cells = []
        for r in range(0, 360, 60):
            dc = openmc.Cell(name=f'drum{r}', fill=drum_reference)
            dc.rotation = [0, 0, REFERENCE_ANGLE + -r + rotation_angle]
            drum_cells.append(dc)

        drums = [openmc.Universe(cells=(dc,)) for dc in drum_cells]
        return drums

    # **************************************************************************************************************************
    #                                                Sec. 1 : MATERIALS
    # **************************************************************************************************************************
    shutdown_layout = validate_gcmr_shutdown_rod_layout(params)
    materials_database = collect_materials_data(params)
    fuel = materials_database[params['Fuel']]
    depleted_fuel_override = _load_depleted_fuel_override(params)
    if depleted_fuel_override is None:
        params['_Operating Fuel Material ID'] = int(fuel.id)
    else:
        fuel = depleted_fuel_override
        materials_database[params['Fuel']] = fuel
    reflector = materials_database[params['Radial Reflector']]
    moderator = materials_database[params['Moderator']]
    booster_materials_list = [materials_database[m] for m in params['Moderator Booster Materials']]

    control_drum_absorber = materials_database[params['Control Drum Absorber']]
    control_drum_reflector = materials_database[params['Control Drum Reflector']]
    shutdown_rod_absorber = materials_database[params['Shutdown Rod Absorber']]
    shutdown_rod_cladding = materials_database[params['Shutdown Rod Cladding']]
    coolant =  materials_database[params['Coolant']]

    # **************************************************************************************************************************
    #                                                Sec. 2 : GEOMETRY: TRISO particles
    # **************************************************************************************************************************

    # TRISO particles
    fuel_pin_region = create_fuel_pin_regions_TRISO(params)
    fuel_materials = []
    for mat in params['Fuel Pin Materials']:
        if mat == None:
            fuel_materials.append(None)
        else:
            material_1 = materials_database[mat]
            fuel_materials.append(material_1)
    # Give the user an error message if the number of materials does not match the number of regions
    assert len(fuel_pin_region) == len(fuel_materials), "The number of regions, {len(fuel_pin_region)} should be\
        the same as the number of introduced materials, {len(fuel_materials)}"

    triso_cells = create_cells(fuel_pin_region, fuel_materials)
    triso_universe = openmc.Universe(cells=triso_cells.values())

    if params['plotting'] == "Y":
        # plotting
        create_universe_plot(materials_database, triso_universe,
                        plot_width = 2.2 * params['Fuel Pin Radii'][-1],
                        num_pixels = 500,
                        font_size = 32,
                        title = "TRISO Particle",
                        fig_size = 8,
                        output_file_name = "TRISO_Particle.png")

    # The fuel universe (TRISO particles with background material in between and moderator material around the TRISO)
    # compact_cell is the fuel compact cell (used in distribcell tally for peaking factor)
    active_core_maxz, active_core_minz, fuel_universe, compact_triso_particles_number, compact_cell = create_TRISO_particles_lattice_universe(params, triso_universe, materials_database)

    # Coolant channels, booster pins, and burnable poison
    # Small coolant channels
    small_coolant_universe = create_universe_from_core_top_and_bottom_planes(params['Coolant Channel Radius'],\
    active_core_maxz, active_core_minz, coolant , materials_database[params['Matrix Material']])

    booster_universe = create_multiregion_pin_universe(
        params['Moderator Booster Radii'],
        booster_materials_list,
        active_core_maxz, active_core_minz,
        materials_database[params['Moderator']]
    )


    # Construct hexagonal cells surrounded by coolant channels
    params['Hex Lattice Radius'] = params['Lattice Pitch'] /np.sqrt(3)
    # Define the boundary of the hexagonal prism with the given edge length
    hex_boundary = openmc.model.hexagonal_prism(edge_length= params['Hex Lattice Radius'])

     # Central-assembly shutdown pin
    central_shutdown_pin_universe = create_shutdown_pin_universe(
        params=params,
        absorber_radius=params['Central Shutdown Rod Radius'],
        clad_radius=params['Central Shutdown Rod Clad Radius'],
        rod_name='central_shutdown_rod',
        active_core_maxz=active_core_maxz,
        active_core_minz=active_core_minz,
        absorber_material=shutdown_rod_absorber,
        cladding_material=shutdown_rod_cladding,
        coolant_material=coolant,
        outer_material=materials_database[params['Moderator']]
    )

    central_shutdown_lattice_hex = openmc.Universe(
        name='central_shutdown_lattice_hex',
        cells=[
            openmc.Cell(
                name='central_shutdown_lattice_cell',
                fill=central_shutdown_pin_universe,
                region=hex_boundary
            )
        ]
    )

    # Surrounding-assembly shutdown pin
    surrounding_shutdown_pin_universe = create_shutdown_pin_universe(
        params=params,
        absorber_radius=params['Surrounding Shutdown Rod Radius'],
        clad_radius=params['Surrounding Shutdown Rod Clad Radius'],
        rod_name='surrounding_shutdown_rod',
        active_core_maxz=active_core_maxz,
        active_core_minz=active_core_minz,
        absorber_material=shutdown_rod_absorber,
        cladding_material=shutdown_rod_cladding,
        coolant_material=coolant,
        outer_material=materials_database[params['Moderator']]
    )

    surrounding_shutdown_lattice_hex = openmc.Universe(
        name='surrounding_shutdown_lattice_hex',
        cells=[
            openmc.Cell(
                name='surrounding_shutdown_lattice_cell',
                fill=surrounding_shutdown_pin_universe,
                region=hex_boundary
            )
        ]
    )
    # Create an instance of HexLattice
    fuel_lattice = openmc.HexLattice()
    # Set the center of the hexagonal lattice
    fuel_lattice.center = (0., 0.)
    # Set the pitch (distance between the centers of adjacent hexagons) of the hexagonal lattice
    fuel_lattice.pitch = (params['Hex Lattice Radius'],)###

    fuel_lattice.outer = openmc.Universe(cells=[openmc.Cell(fill= materials_database[params['Moderator']])]) # inner_fill or moderator_universe
    fuel_lattice.universes =  [[small_coolant_universe]*6, [fuel_universe]]
    fuel_lattice_hex = openmc.Universe(cells=[openmc.Cell(fill=fuel_lattice, region=hex_boundary)])

    # Booster Lattice
    booster_lattice = openmc.HexLattice()
    booster_lattice.center = (0., 0.)
    booster_lattice.pitch = (params['Hex Lattice Radius'],)###
    booster_lattice.outer = openmc.Universe(cells=[openmc.Cell(fill= materials_database[params['Moderator']])])
    booster_lattice.universes = [[small_coolant_universe]*6, [booster_universe]]
    booster_lattice_hex = openmc.Universe(cells=[openmc.Cell(fill=booster_lattice, region=hex_boundary)])

    # Coolant Lattice
    coolant_lattice = openmc.HexLattice()
    coolant_lattice.center = (0., 0.)
    coolant_lattice.pitch = (params['Hex Lattice Radius'],)
    coolant_lattice.outer = openmc.Universe(cells=[openmc.Cell(fill= materials_database[params['Moderator']])])
    coolant_lattice.universes = [[small_coolant_universe]*6, [openmc.Universe(cells=[openmc.Cell(fill= materials_database[params['Moderator']])])]]
    coolant_lattice_hex = openmc.Universe(cells=[openmc.Cell(fill=coolant_lattice, region=hex_boundary)])

    # **************************************************************************************************************************
    #                                                Sec. 3 : Fuel ASSEMBLY
    # **************************************************************************************************************************

    # assembly_universe, assembly_fuel_cells = create_assembly(params['Assembly Rings'] , params['Lattice Pitch'],\
    #  openmc.Universe(cells=[openmc.Cell(fill= materials_database[params['Moderator']])]),\
    #  fuel_lattice_hex, booster_lattice_hex, outer_ring=None, simplified_output=False)

    assembly_inner_fill = openmc.Universe(
        cells=[
            openmc.Cell(
                fill=materials_database[params['Moderator']]
            )
        ]
    )

    assembly_universe, assembly_fuel_cells = create_assembly(
        num_rings=params['Assembly Rings'],
        lattice_pitch=params['Lattice Pitch'],
        inner_fill=assembly_inner_fill,
        fuel_pin=fuel_lattice_hex,
        moderator_pin=booster_lattice_hex,
        outer_ring=None,
        simplified_output=False
    )

    central_shutdown_assembly_universe, central_shutdown_fuel_cells = (
        create_assembly(
            num_rings=params['Assembly Rings'],
            lattice_pitch=params['Lattice Pitch'],
            inner_fill=assembly_inner_fill,
            fuel_pin=fuel_lattice_hex,
            moderator_pin=booster_lattice_hex,
            shutdown_pin=central_shutdown_lattice_hex,
            shutdown_ring=params['Central Shutdown Rod Ring'],
            number_of_shutdown_rods=params[
                'Central Shutdown Rod Count'
            ],
            outer_ring=None,
            simplified_output=False
        )
    )

    surrounding_shutdown_assembly_universe, surrounding_shutdown_fuel_cells = (
        create_assembly(
            num_rings=params['Assembly Rings'],
            lattice_pitch=params['Lattice Pitch'],
            inner_fill=assembly_inner_fill,
            fuel_pin=fuel_lattice_hex,
            moderator_pin=booster_lattice_hex,
            shutdown_pin=surrounding_shutdown_lattice_hex,
            shutdown_ring=params['Surrounding Shutdown Rod Ring'],
            number_of_shutdown_rods=params[
                'Surrounding Shutdown Rod Count'
            ],
            outer_ring=None,
            simplified_output=False
        )
    )

    print(
        "Normal assembly fuel positions:",
        assembly_fuel_cells
    )
    print(
        "Central shutdown assembly fuel positions:",
        central_shutdown_fuel_cells
    )
    print(
        "Surrounding shutdown assembly fuel positions:",
        surrounding_shutdown_fuel_cells
    )


    if params['plotting'] == "Y":
    # plotting

        create_universe_plot(materials_database, assembly_universe,
                plot_width =      2 *params['Lattice Pitch'] * params['Assembly Rings']  ,
                num_pixels = 5000,
                font_size = 32,
                title = "Fuel Assembly",
                fig_size = 8,
                output_file_name = "Fuel Assembly.png")

        create_universe_plot(materials_database, assembly_universe,
                plot_width =      0.3 * params['Lattice Pitch'] * params['Assembly Rings']  ,
                num_pixels = 5000,
                font_size = 32,
                title = "Fuel Assembly",
                fig_size = 8,
                output_file_name = "Fuel Assembly (zoomed in).png")



    # Corner and Edge Assemblies
    """
    The edge and corner assemblies are special cases of the normal assembly.
    If nothing were done, moderator rods would appear as half-rods in the outer region of the assembled core.
    To address this, there are two options:
    1- Keep moderator pins in the outer region.
    2- Remove moderator pins in the outer region.

    Option 1 requires defining a graphite assembly with moderator rods in part of the outer region
    and using it to surround the core.
    Option 2 requires defining edge and corner assemblies that do not have moderator pins in part of the outer region.

    We use option 2, since it introduces a relatively effective parasitic absorber (H-1)
    between the core and the reflector.
    The easiest way to define these special assemblies is to define a special outer ring
    where only part of the ring has moderator cells, then perform a cyclic rotation of the pin list,
    which effectively rotates the assembly using the outer pins as a reference.
    The defining characteristic of these special assemblies is that edge assemblies have 4 sides
    with moderator pins, while corner assemblies have 3 sides with moderator pins.

    Due to the way OpenMC numbers pins in a HexLattice, the easiest approach is to construct a
    reference outer ring for both edge and corner cases based on the numbering convention,
    then apply a cyclic rotation to place these rings in the correct position.
    """

    # Corner assembly universe
    corner_ring_ref = [coolant_lattice_hex]*((params['Assembly Rings']-1)*3+1) + [booster_lattice_hex]*((params['Assembly Rings']-1)*3-1)
    corner_ring_1 = cyclic_rotation(corner_ring_ref, (params['Assembly Rings']-1)*3)
    corner_rings = [corner_ring_1] + [cyclic_rotation(corner_ring_1, (params['Assembly Rings']-1)*i) for i in range(1,6)]
    corner_assembly_universe = [create_assembly(params['Assembly Rings'], params['Lattice Pitch'], openmc.Universe(cells=[openmc.Cell(fill= materials_database[params['Moderator']])]),\
     fuel_lattice_hex, booster_lattice_hex, outer_ring=cr, simplified_output=True) for cr in corner_rings]

    # Edge assembly universe
    edge_ring_ref = [coolant_lattice_hex]*((params['Assembly Rings']-1)*2+1) + [booster_lattice_hex]*((params['Assembly Rings']-1)*4-1)
    edge_ring_1 = cyclic_rotation(edge_ring_ref, (params['Assembly Rings']-1)*4)
    edge_rings = [edge_ring_1] + [cyclic_rotation(edge_ring_1, (params['Assembly Rings']-1)*i) for i in range(1,6)]
    edge_assembly_universe = [create_assembly(params['Assembly Rings'], params['Lattice Pitch'], openmc.Universe(cells=[openmc.Cell(fill= materials_database[params['Moderator']])]),\
     fuel_lattice_hex, booster_lattice_hex, outer_ring=er) for er in edge_rings]

    # **************************************************************************************************************************
    #                                           Sec. 4 : User-Defined Parameters (Control Drums)
    # **************************************************************************************************************************

    # Drum Assembly

    drums = create_drums_universe_CGMR(params, absorber_thickness = params['Drum Absorber Thickness'],
                                  drum_radius = params['Drum Radius'],
                          control_drum_absorber_material = control_drum_absorber,
                          control_drum_reflector_material = control_drum_reflector)



    # **************************************************************************************************************************
    #                                           Sec. 5 : User-Defined Parameters (Core)
    # **************************************************************************************************************************



    active_core = openmc.HexLattice()
    active_core.center = (0., 0.)
    # the height of the hexagonal of one fuel assembly
    active_core.pitch = (params['Assembly FTF'],)
    active_core.outer = openmc.Universe(cells=[openmc.Cell(fill= materials_database[params['Radial Reflector']])])  # reflector Area

    # rings = [[assembly_universe]]
    # assembly_number = 1
    # for n in range(1,  params['Core Rings']-1):
    #     ring_cells = 6*n
    #     rings.insert(0, [assembly_universe]*ring_cells)
    #     assembly_number += ring_cells

    # Center: one assembly with 12 large shutdown rods
    rings = [[central_shutdown_assembly_universe]]

    assembly_number = 1
    surrounding_shutdown_assembly_count = shutdown_layout[
        'surrounding_assembly_count'
    ]

    for n in range(1, params['Core Rings'] - 1):
        ring_cells = 6 * n

        if n == 1:
            # First core ring: six assemblies containing the configured
            # number of smaller shutdown rods per assembly.
            rings.insert(
                0,
                [surrounding_shutdown_assembly_universe] * ring_cells
            )
        else:
            # All remaining inner-core assemblies are normal.
            rings.insert(
                0,
                [assembly_universe] * ring_cells
            )

        assembly_number += ring_cells

    rings.insert(0, flatten_list([[ca] + [ea]*( params['Core Rings']-2)\
        for (ca, ea) in zip(corner_assembly_universe, edge_assembly_universe)]))
    rings.insert(0, flatten_list([[openmc.Universe(cells =\
        [openmc.Cell(fill= materials_database[params['Radial Reflector']])])] +\
            [cd]*( params['Core Rings']-1) for cd in drums]))
    modeled_drum_count = (params['Core Rings'] - 1) * len(drums)
    if int(params['Drum Count']) != modeled_drum_count:
        raise ValueError(
            f"Drum Count is {params['Drum Count']}, but the GCMR core "
            f"lattice contains {modeled_drum_count} drum positions."
        )
    active_core.universes = rings
    outer_surface = openmc.ZCylinder(r=params['Core Radius'], boundary_type='vacuum')
    active_core_cell = openmc.Cell(fill=active_core, region=-outer_surface & -active_core_maxz & +active_core_minz)
    active_core_universe = openmc.Universe(cells=[active_core_cell])


    if params['plotting'] == "Y":
        core_state = (
            'shutdown_ARI'
            if params['Shutdown Margin Calc']
            else 'operation_ARO'
        )

        print(
            "Saving GCMR plot:",
            f"Core_{core_state}.png"
        )

        create_universe_plot(
            materials_database,
            active_core_universe,
            plot_width=2.2 * params['Core Radius'],
            num_pixels=2000,
            font_size=32,
            title=f"Core - {core_state}",
            fig_size=8,
            output_file_name=f"Core_{core_state}.png"
        )

        create_universe_plot(
            materials_database,
            active_core_universe,
            plot_width=(
                0.5
                * params['Assembly FTF']
                * params['Core Rings']
            ),
            num_pixels=2000,
            font_size=32,
            title=f"Core - {core_state} - Zoomed",
            fig_size=8,
            output_file_name=(
                f"Core_{core_state}_zoomed.png"
            )
        )

        # Plot the central shutdown assembly separately so the clearances
        # around its shutdown positions remain visible when the figure is
        # resized. The view scales with the user-selected rod ring, lattice
        # pitch, and clad radius; it does not alter the modeled geometry.
        central_shutdown_plot_width = 2.0 * (
            params['Central Shutdown Rod Ring']
            * params['Lattice Pitch']
            + params['Central Shutdown Rod Clad Radius']
            + 0.5 * params['Lattice Pitch']
        )

        print(
            "Saving GCMR plot:",
            f"Central_Shutdown_Assembly_{core_state}.png"
        )

        create_universe_plot(
            materials_database,
            central_shutdown_assembly_universe,
            plot_width=central_shutdown_plot_width,
            num_pixels=2000,
            font_size=32,
            title=(
                f"Central Shutdown Assembly - {core_state} - "
                "Geometry Detail"
            ),
            fig_size=8,
            output_file_name=(
                f"Central_Shutdown_Assembly_{core_state}.png"
            )
        )
    # if params['plotting'] == "Y":
    #         create_universe_plot(materials_database, active_core_universe,
    #         plot_width = 2.2 * params['Core Radius'],
    #         num_pixels = 500,
    #         font_size = 32,
    #         title = "Core",
    #         fig_size = 8,
    #         output_file_name = "Core.png")

    # if params['plotting'] == "Y":
    #         create_universe_plot(materials_database, active_core_universe,
    #         plot_width = 0.5 * params['Assembly FTF'] *  params['Core Rings'] ,
    #         num_pixels = 500,
    #         font_size = 32,
    #         title = "Core",
    #         fig_size = 8,
    #         output_file_name = "Core (zoomed in).png")

    # **************************************************************************************************************************
    #                                                Sec. 6 : VOLUME INFO for Depletion
    # **************************************************************************************************************************
    # The compact fuel volume defined earlier has a height of 4
    params['Lattice Compact Volume'] =  cylinder_volume(params['Compact Fuel Radius'], 4)

    # outer_fuel_ring_count = 6 * (params['Core Rings'] - 1)  # corner + edge assemblies not counted in assembly_number
    # core_fuel_cells = (assembly_number + outer_fuel_ring_count) * assembly_fuel_cells

    outer_fuel_ring_count = 6 * (
        params['Core Rings'] - 1
    )

    central_shutdown_assembly_count = 1
    surrounding_shutdown_assembly_count = int(
        params['Surrounding Shutdown Assembly Count']
    )

    # assembly_number includes:
    # 1 center + 6 first-ring assemblies + all other inner assemblies
    normal_inner_assembly_count = (
        assembly_number
        - central_shutdown_assembly_count
        - surrounding_shutdown_assembly_count
    )

    core_fuel_cells = (
        normal_inner_assembly_count
        * assembly_fuel_cells

        + central_shutdown_assembly_count
        * central_shutdown_fuel_cells

        + surrounding_shutdown_assembly_count
        * surrounding_shutdown_fuel_cells

        + outer_fuel_ring_count
        * assembly_fuel_cells
    )
    expected_fuel_cells = calculate_gcmr_fuel_compact_count(params)
    if core_fuel_cells != expected_fuel_cells:
        raise ValueError(
            f"GCMR lattice contains {core_fuel_cells} fuel positions, but "
            f"the shared geometry calculation expects {expected_fuel_cells}."
        )
    params['GCMR Fuel Compact Count'] = core_fuel_cells

    print("Normal inner assemblies:", normal_inner_assembly_count)
    print(
        "Central shutdown assemblies:",
        central_shutdown_assembly_count
    )
    print(
        "Surrounding shutdown assemblies:",
        surrounding_shutdown_assembly_count
    )
    print("Total core fuel positions:", core_fuel_cells)
    core_compact_volume = cylinder_volume(params['Compact Fuel Radius'], params['Active Height']) * core_fuel_cells
    core_triso_number = core_compact_volume / params['Lattice Compact Volume'] * compact_triso_particles_number
    kernel_volume = sphere_volume(params['Fuel Pin Radii'][0])
    fuel_volume = core_triso_number * kernel_volume
    fuel.volume = fuel_volume
    all_materials = (
        fuel_materials
        + [fuel, reflector, moderator]
        + booster_materials_list
        + [
            control_drum_absorber,
            coolant,
            control_drum_reflector,
            shutdown_rod_absorber,
            shutdown_rod_cladding,
        ]
    )

    # Remove None materials
    all_materials_cleaned_list = [item for item in all_materials if item is not None]
    materials = openmc.Materials(
        list(dict.fromkeys(all_materials_cleaned_list))
    )

    openmc.Materials.cross_sections = params['cross_sections_xml_location']
    materials.export_to_xml()
    core = openmc.Universe(cells=[active_core_cell])
    core_geometry = openmc.Geometry(core)
    core_geometry.export_to_xml()

    # **************************************************************************************************************************
    #                                                Sec. 1.7 : TALLIES
    # **************************************************************************************************************************

    tallies_file = openmc.Tallies()

    group_edges = np.array([1e-5, 6.7e-2, 3.2e-1, 1, 4, 9.88, 4.81e1, 4.54e2, 4.9e4, 1.83e5, 8.21e5, 4e7])  # 11 energy groups from HPMR report table 5 in eV
    groups = openmc.mgxs.EnergyGroups(group_edges)

    mgxs_lib = openmc.mgxs.Library(core_geometry)
    mgxs_lib.energy_groups = groups
    mgxs_lib.legendre_order     = 1
    mgxs_lib.mgxs_types = ['absorption', 'diffusion-coefficient', 'transport', 'scatter matrix', 'total', 'scatter']
    mgxs_lib.domain_type = 'universe'
    mgxs_lib.domains = [core]
    mgxs_lib.build_library()
    mgxs_lib.add_to_tallies_file(tallies_file, merge=False)
    add_dynamic_shielding_tallies(params, core_geometry, tallies_file, group_edges)

    # Peaking factor tally (mesh-based for GCMR to avoid slow distribcell on stochastic TRISO geometry).
    # Uses a 20×20 mesh with a material filter on the fuel kernel for accurate spatial power distribution.
    mesh = openmc.RegularMesh()
    mesh.dimension = [20, 20, 1]
    mesh.lower_left = [-params['Core Radius'], -params['Core Radius'], -2]
    mesh.upper_right = [params['Core Radius'], params['Core Radius'], 2]

    mesh_filter = openmc.MeshFilter(mesh)
    kernel_material = fuel_materials[0]  # The first material is the fuel kernel (e.g., UN, UCO)
    material_filter = openmc.MaterialFilter([kernel_material])

    pin_power = openmc.Tally(name='pin_power_kappa')
    pin_power.scores = ['kappa-fission']
    pin_power.filters = [mesh_filter, material_filter]
    tallies_file.append(pin_power)
    tallies_file.export_to_xml()
    # **************************************************************************************************************************
    #                                                Sec. 7 : SIMULATION
    # **************************************************************************************************************************

    # OpenMC simulation parameters




    batches = 100
    inactive = 50
    if 'Particles' in params.keys():
        particles = int(params['Particles'])#1000
    else:
        particles = 2000

    settings_file = openmc.Settings()
    settings_file.batches = batches
    settings_file.inactive = inactive
    settings_file.particles = particles
    settings_file.output = {'tallies': True}

    if '_OpenMC Seed' in params:
        settings_file.seed = int(params['_OpenMC Seed'])

    settings_file.temperature = {
        'default': params['Common Temperature'],
        'method': 'interpolation',
        'tolerance': 50.0
}

    # Define a cylindrical source distribution uniform over the core area.
    # PowerLaw(0, R, n=2) gives PDF ∝ r, which is uniform per unit area (area element = r dr dθ).
    # This is preferred over Uniform(0, R) which over-weights the center and slows convergence.
    r = openmc.stats.PowerLaw(0, params['Core Radius'], n=2)
    theta = openmc.stats.Uniform(0, 2*np.pi)
    z = openmc.stats.Uniform(-2, 2)
    uniform_cyl = openmc.stats.CylindricalIndependent(r, theta, z)
    src = openmc.Source(space=uniform_cyl)
    src.only_fissionable = True

    settings_file.source = src

    settings_file.export_to_xml()
