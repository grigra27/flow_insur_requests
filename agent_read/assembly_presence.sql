CREATE VIEW agent_assembly_presence WITH (security_barrier=true) AS
SELECT id,
       equipment_assembly_cost_basis <> '' AS basis_present,
       equipment_assembly_terms <> '' AS terms_present
FROM summaries_insurerresponse

