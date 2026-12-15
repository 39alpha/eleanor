ALTER TABLE equilibrium_space ADD COLUMN overall_affinity DOUBLE PRECISION;

UPDATE equilibrium_space
SET overall_affinity = COALESCE((custom_properties->>'overall_affinity')::double precision, 0.0)
WHERE stage = 'eq6';

UPDATE equilibrium_space
SET custom_properties = custom_properties - 'overall_affinity'
WHERE custom_properties ? 'overall_affinity';

ALTER TABLE equilibrium_reactants ADD COLUMN rate_mol_per_s DOUBLE PRECISION;
ALTER TABLE equilibrium_reactants ADD COLUMN rate_mol_per_s_cm2 DOUBLE PRECISION;
ALTER TABLE equilibrium_reactants ADD COLUMN surface_area DOUBLE PRECISION;
