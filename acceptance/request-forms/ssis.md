# Upstream request forms, for the Shared SI team

Generated from `acceptance/fixtures/manifest.yaml` by `pdm run acceptance-register`; do not edit by hand.

The upstream requests the acceptance suite's fixtures answer, each with the platform operation it
serves (its `OP-` id, or the requirement where the operation is missing) and why it has this
form. They are initial versions, from the published API documentation and live checks
where the operation exists and a draft where it does not, for the EVS, caDSR and Shared SI teams
to refine as needed, each change with the approval of the branch chief or a delegate.

Two kinds of request are answered whatever their form: EVS concept requests, by rules over one
recording per concept (below), and requests whose parameters the service is shown to ignore.

## Shared SI: graph identities, and the query text

The Shared SI Service names no release (S-1, S-2): the NCIt and caDSR graphs each carry an
untyped `dc:date`, in two formats, and only NCIt an `owl:versionInfo`; the identity query below
reads them (A3.7.1). For the SPARQL endpoint the suite prescribes the query text: each query
below is matched with runs of whitespace collapsed, sent as a form-encoded POST (a direct POST
of the query is refused) asking for `application/sparql-results+json`. Bounded identities ask for
three rows; content asks for at most the shared remaining maximum + 1, to detect a cut. The
bounded variants reuse recorded answers as explicitly crafted fixtures. Public-ID projections
are crafted in memory: element queries group publicId and value queries select distinct
publicId/value/concept before LIMIT. Historical bounded captures are not complete current
distinct answers; cap scenarios use 1001 synthetic distinct IDs. Original queries stay below
as recorded evidence. Teams may propose changes
to any form. The façade answers HTML unless `Accept: application/json` is sent, and a
missing argument with HTTP 200 (X-15).

## Requests

| Operation | Request | Expected | Made | Rationale | Fixture |
|---|---|---|---|---|---|
| OP-S02 | `GET ssis /si-api/v1/database/graph_names?limit=100` with `Accept: application/json` | 200 | recorded | The graphs the façade names. Neither Thesaurus.owl nor Thesaurus.rdf is among them, though the SPARQL endpoint serves both. Frozen: Historical production-configured REST facade; source provenance grants no permission. | `recorded/ssis/graph-names.json` |
| OP-S02 | `GET ssis /si-api/v1/database/graph_names?limit=100` with no header | 200 | recorded | The same request without Accept: HTTP 200 with an HTML table, though the swagger declares JSON. The fixture naming Accept answers a request that carries it; this one any other (M3.2, X-15). Frozen: Historical production-configured REST facade and HTML response; retain unchanged. | `recorded/ssis/graph-names-html.json` |
| OP-S02 | `GET ssis /si-api/v1/database/graph_names` with `Accept: application/json` | 200 | recorded | Without its required limit: HTTP 200 with apiResponse type E, "Error executing SPARQL query" (X-15). upstream/masked-error serves this answer to well-formed requests. Frozen: Historical production-configured REST facade without a work limit. | `recorded/ssis/graph-names-without-limit.json` |
| OP-S02 | `GET ssis /si-api/v1/data_elements/with_concept_id?graph_name=http://cbiit.nci.nih.gov/caDSR&resource_name=caDSR&dec_pub_id=2226947` with `Accept: application/json` | 200 | recorded | The data elements of one data element concept, Person Sex (2226947, the concept of 2200604). The façade's nearest operation to a concept's data elements is keyed by the DEC's public id, not by a concept code. Frozen: Historical production-configured REST facade; source provenance grants no permission. | `recorded/ssis/data-elements-of-dec-2226947.json` |
| OP-S02 | `GET ssis /si-api/v1/data_elements/with_concept_id?graph_name=http://cbiit.nci.nih.gov/caDSR&resource_name=caDSR` with `Accept: application/json` | 200 | recorded | Without its required dec_pub_id: HTTP 200 with apiResponse type I, "No data found", a missing argument answered as an empty result (X-15). Frozen: Historical production-configured REST facade masked response; retain unchanged. | `recorded/ssis/data-elements-without-dec.json` |
| OP-S02 | `GET ssis /si-api/v1/data_elements/with_specific_object_class?graph_name=http://cbiit.nci.nih.gov/caDSR&resource_name=caDSR&concept_id=C25190` with `Accept: application/json` | 200 | recorded | The data elements whose object class is Person (C25190): exactly 1,000 rows with apiResponse type S, where the caDSR graph holds 2,088. The cap is silent (A5.4), and the same 1,000 came back in another order a few minutes later. Frozen: Historical production-configured REST facade with a silent row cap. | `recorded/ssis/data-elements-of-object-class-c25190.json` |
| OP-S01 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | The release identity of the NCIt and caDSR graphs: owl:versionInfo and dc:date, two untyped dates in two formats ("September 28, 2026" and "2026-07-01"), the stand-in for OP-S03 (A3.7.1). Frozen: Historical identity query without LIMIT; bounded identity evidence is separately crafted. | `recorded/ssis-sparql/graph-identities.json` |
| OP-S01 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | crafted for A3.7.1 and M6.1; bounded identities or remaining shared result capacity plus one sentinel. | Bounded query under the shared result cap; reuses the recorded answer as crafted. | `crafted/ssis-sparql/graph-identities-bounded.json` |
| OP-S01 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | The data elements that use Gender (C17357) as an object class, property or permissible value concept, main or minor (find_data_elements_for_concept). | `recorded/ssis-sparql/data-elements-c17357.json` |
| OP-S01 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | The data elements that use C116977, none: an empty answer (find_data_elements_for_concept, X-4). | `recorded/ssis-sparql/data-elements-c116977.json` |
| OP-S01 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | The same, over C17357 and its descendants in NCIt's hierarchy (A5.4). | `recorded/ssis-sparql/data-elements-c17357-descendants.json` |
| OP-S01 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | The same over Disease or Disorder (C2991) and its descendants: 1,001 rows, so more exist than the tool's maximum (A5.4). Frozen: Historical broad closure and capped rows; no work bound. | `recorded/ssis-sparql/data-elements-c2991-descendants.json` |
| OP-S01 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | The permissible values of data element 2200604 with the concepts their value meanings stand for, asked by its registry id alone: the caller's value never goes into the query text (A7.7), and the server picks it by exact equality (get_concept_for_permissible_value). | `recorded/ssis-sparql/values-of-2200604.json` |
| OP-S04 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | crafted for get_concept_for_permissible_value; latest numeric version first, exact value and main concept only. | Preserve the latest version without values and values without main concepts; minor concepts do not compete. | `crafted/ssis-sparql/values-of-2200604-optional.json` |
| OP-S04 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | The permissible values whose value meaning stands for Male (C20197), each with its data element and concept: the reverse lookup no façade operation offers. | `recorded/ssis-sparql/values-c20197.json` |
| OP-S04 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | The permissible values that stand for Gender (C17357): find_data_elements_for_concept with includePermissibleValues. | `recorded/ssis-sparql/values-c17357.json` |
| OP-S04 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | crafted for A3.7.1 and M6.1; bounded identities or remaining shared result capacity plus one sentinel. | Bounded query under the shared result cap; reuses the recorded answer as crafted. | `crafted/ssis-sparql/values-c17357-bounded.json` |
| OP-S04 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | The same over C17357 and its descendants, each value naming its concept (A5.4). | `recorded/ssis-sparql/values-c17357-descendants.json` |
| OP-S04 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | crafted for A3.7.1 and M6.1; bounded identities or remaining shared result capacity plus one sentinel. | Bounded query under the shared result cap; reuses the recorded answer as crafted. | `crafted/ssis-sparql/values-c17357-descendants-bounded.json` |
| OP-S01 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | The data elements that use Ewing Sarcoma (C4817): ground_value's data element hop. | `recorded/ssis-sparql/data-elements-c4817.json` |
| OP-S04 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | The permissible values that stand for Ewing Sarcoma (C4817): ground_value's value hop. | `recorded/ssis-sparql/values-c4817.json` |
| OP-S04 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | crafted for A3.7.1 and M6.1; bounded identities or remaining shared result capacity plus one sentinel. | Bounded query under the shared result cap; reuses the recorded answer as crafted. | `crafted/ssis-sparql/values-c4817-bounded.json` |
| OP-S01 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | The data elements that use Disease or Disorder (C2991), 1,001 rows: ground_value's data element hop reaches its bound. Frozen: Historical 1001-row cap with duplicate public IDs; not a complete distinct result. | `recorded/ssis-sparql/data-elements-c2991.json` |
| OP-S04 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | The permissible values that stand for Disease or Disorder (C2991), 461 rows: ground_value's value hop, complete while the data element hop is cut. Frozen: Historical C2991 evidence retained with its capped companion queries. | `recorded/ssis-sparql/values-c2991.json` |
| OP-S01 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | #370: anonymous public-ID role and unpaired status evidence. | `recorded/ssis-sparql/data-elements-statuses-c116977.json` |
| OP-S01 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | #370: anonymous public-ID role and unpaired status evidence. | `recorded/ssis-sparql/data-elements-statuses-c17357-descendants.json` |
| OP-S01 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | #370: anonymous public-ID role and unpaired status evidence. | `recorded/ssis-sparql/data-elements-statuses-c17357.json` |
| OP-S01 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | #370: anonymous public-ID role and unpaired status evidence. Frozen: Unrestricted-depth closure; output LIMIT is not a work bound. | `recorded/ssis-sparql/data-elements-statuses-c25332-descendants.json` |
| OP-S01 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | #370: anonymous public-ID role and unpaired status evidence. | `recorded/ssis-sparql/data-elements-statuses-c25332.json` |
| OP-S01 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | #370: anonymous public-ID role and unpaired status evidence. Frozen: Historical broad closure and capped rows; no work bound. | `recorded/ssis-sparql/data-elements-statuses-c2991-descendants.json` |
| OP-S01 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | #370: anonymous public-ID role and unpaired status evidence. Frozen: Historical capped C2991 evidence; not a refresh target. | `recorded/ssis-sparql/data-elements-statuses-c2991.json` |
| OP-S01 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | #370: anonymous public-ID role and unpaired status evidence. | `recorded/ssis-sparql/data-elements-statuses-c4817.json` |
| OP-S01 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | #370: anonymous public-ID role and unpaired status evidence. | `recorded/ssis-sparql/data-elements-statuses-c48179.json` |
| OP-S01 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | #370: anonymous public-ID role and unpaired status evidence. | `recorded/ssis-sparql/data-elements-statuses-c49508.json` |
| OP-S01 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | #365: newly recorded public-ID query with complete graph role tuples. | `recorded/ssis-sparql/data-elements-roles-c17357.json` |
| OP-S01 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | #365: newly recorded expanded role query for Gender. | `recorded/ssis-sparql/data-elements-roles-c17357-descendants.json` |
| OP-S01 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | #365: newly recorded empty role query. | `recorded/ssis-sparql/data-elements-roles-c116977.json` |
| OP-S01 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | #365: newly recorded bounded Disease role query. Frozen: Historical capped C2991 evidence; not a refresh target. | `recorded/ssis-sparql/data-elements-roles-c2991.json` |
| OP-S01 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | #365: newly recorded bounded expanded Disease role query. Frozen: Historical broad closure and capped rows; no work bound. | `recorded/ssis-sparql/data-elements-roles-c2991-descendants.json` |
| OP-S01 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | #365: newly recorded Ewing sarcoma role query used in grounding. | `recorded/ssis-sparql/data-elements-roles-c4817.json` |
| OP-S01 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | #365: live 2178439 order-one graph-main inversion evidence. | `recorded/ssis-sparql/data-elements-roles-c49508.json` |
| OP-S01 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | #365: live mixed-role and 2178439 order-zero evidence; exact probe. | `recorded/ssis-sparql/data-elements-roles-c25332.json` |
| OP-S01 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 200 | recorded | #365: live mixed-role descendant query; expanded probe. Frozen: Unrestricted-depth closure; output LIMIT is not a work bound. | `recorded/ssis-sparql/data-elements-roles-c25332-descendants.json` |
| OP-S01 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, form `query` (below) | 403 | recorded | The inspection layer's refusal of a query it does not pass: HTTP 403 with an HTML body. ssis/query-rejected serves it to every query. Frozen: Historical refused transitive query; never replay as a recording plan. | `recorded/ssis-sparql/query-refused.json` |
| OP-S01 | `POST ssis-sparql /sparql` with `Accept: application/sparql-results+json`, `Content-Type: application/sparql-query`, body as written (below) | 403 | recorded | The identity query as a direct POST (application/sparql-query, SPARQL 1.1 protocol): refused with HTTP 403 and an HTML body, so a server that asks this way gets no answer. Frozen: Historical refused direct SPARQL body; never replay as a recording plan. | `recorded/ssis-sparql/graph-identities-direct.json` |

## Query texts

### `recorded/ssis-sparql/graph-identities.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT ?graph ?version ?date
WHERE {
  VALUES ?graph { <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.rdf> <http://cbiit.nci.nih.gov/caDSR> }
  GRAPH ?graph {
    ?ontology dc:date ?date .
    OPTIONAL { ?ontology owl:versionInfo ?version }
  }
}
```

### `recorded/ssis-sparql/data-elements-c17357.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT ?id ?version (MIN(?label) AS ?name)
WHERE {
  VALUES ?concept { ncit:C17357 }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?role { cadsr:main_concept cadsr:minor_concept }
    ?node ?role ?concept .
    { VALUES ?part { mdr:Object_Class mdr:Property } ?element ?part ?node . }
    UNION
    { ?value cadsr:has_concept ?node . ?element mdr:permitted_value ?value . }
    ?element cadsr:publicId ?id ;
      mdr:version ?version ;
      rdfs:label ?label .
  }
}
GROUP BY ?id ?version
ORDER BY ?id ?version
LIMIT 1001
```

### `recorded/ssis-sparql/data-elements-c116977.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT ?id ?version (MIN(?label) AS ?name)
WHERE {
  VALUES ?concept { ncit:C116977 }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?role { cadsr:main_concept cadsr:minor_concept }
    ?node ?role ?concept .
    { VALUES ?part { mdr:Object_Class mdr:Property } ?element ?part ?node . }
    UNION
    { ?value cadsr:has_concept ?node . ?element mdr:permitted_value ?value . }
    ?element cadsr:publicId ?id ;
      mdr:version ?version ;
      rdfs:label ?label .
  }
}
GROUP BY ?id ?version
ORDER BY ?id ?version
LIMIT 1001
```

### `recorded/ssis-sparql/data-elements-c17357-descendants.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT ?id ?version (MIN(?label) AS ?name)
WHERE {
  GRAPH <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.rdf> {
    ?concept rdfs:subClassOf* ncit:C17357 .
  }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?role { cadsr:main_concept cadsr:minor_concept }
    ?node ?role ?concept .
    { VALUES ?part { mdr:Object_Class mdr:Property } ?element ?part ?node . }
    UNION
    { ?value cadsr:has_concept ?node . ?element mdr:permitted_value ?value . }
    ?element cadsr:publicId ?id ;
      mdr:version ?version ;
      rdfs:label ?label .
  }
}
GROUP BY ?id ?version
ORDER BY ?id ?version
LIMIT 1001
```

### `recorded/ssis-sparql/data-elements-c2991-descendants.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT ?id ?version (MIN(?label) AS ?name)
WHERE {
  GRAPH <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.rdf> {
    ?concept rdfs:subClassOf* ncit:C2991 .
  }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?role { cadsr:main_concept cadsr:minor_concept }
    ?node ?role ?concept .
    { VALUES ?part { mdr:Object_Class mdr:Property } ?element ?part ?node . }
    UNION
    { ?value cadsr:has_concept ?node . ?element mdr:permitted_value ?value . }
    ?element cadsr:publicId ?id ;
      mdr:version ?version ;
      rdfs:label ?label .
  }
}
GROUP BY ?id ?version
ORDER BY ?id ?version
LIMIT 1001
```

### `recorded/ssis-sparql/values-of-2200604.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT ?version ?value ?concept ?role
WHERE {
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?role { cadsr:main_concept cadsr:minor_concept }
    ?element cadsr:publicId "2200604" ;
      mdr:version ?version ;
      mdr:permitted_value ?pv .
    ?pv mdr:value ?value ;
      cadsr:has_concept ?node .
    ?node ?role ?concept .
  }
}
ORDER BY ?version ?value ?role ?concept
LIMIT 1001
```

### `recorded/ssis-sparql/values-c20197.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT DISTINCT ?id ?version ?value ?concept
WHERE {
  VALUES ?concept { ncit:C20197 }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?role { cadsr:main_concept cadsr:minor_concept }
    ?node ?role ?concept .
    ?pv cadsr:has_concept ?node ;
      mdr:value ?value .
    ?element mdr:permitted_value ?pv ;
      cadsr:publicId ?id ;
      mdr:version ?version .
  }
}
ORDER BY ?id ?version ?value ?concept
LIMIT 1001
```

### `recorded/ssis-sparql/values-c17357.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT DISTINCT ?id ?version ?value ?concept
WHERE {
  VALUES ?concept { ncit:C17357 }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?role { cadsr:main_concept cadsr:minor_concept }
    ?node ?role ?concept .
    ?pv cadsr:has_concept ?node ;
      mdr:value ?value .
    ?element mdr:permitted_value ?pv ;
      cadsr:publicId ?id ;
      mdr:version ?version .
  }
}
ORDER BY ?id ?version ?value ?concept
LIMIT 1001
```

### `recorded/ssis-sparql/values-c17357-descendants.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT DISTINCT ?id ?version ?value ?concept
WHERE {
  GRAPH <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.rdf> {
    ?concept rdfs:subClassOf* ncit:C17357 .
  }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?role { cadsr:main_concept cadsr:minor_concept }
    ?node ?role ?concept .
    ?pv cadsr:has_concept ?node ;
      mdr:value ?value .
    ?element mdr:permitted_value ?pv ;
      cadsr:publicId ?id ;
      mdr:version ?version .
  }
}
ORDER BY ?id ?version ?value ?concept
LIMIT 1001
```

### `recorded/ssis-sparql/data-elements-c4817.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT ?id ?version (MIN(?label) AS ?name)
WHERE {
  VALUES ?concept { ncit:C4817 }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?role { cadsr:main_concept cadsr:minor_concept }
    ?node ?role ?concept .
    { VALUES ?part { mdr:Object_Class mdr:Property } ?element ?part ?node . }
    UNION
    { ?value cadsr:has_concept ?node . ?element mdr:permitted_value ?value . }
    ?element cadsr:publicId ?id ;
      mdr:version ?version ;
      rdfs:label ?label .
  }
}
GROUP BY ?id ?version
ORDER BY ?id ?version
LIMIT 1001
```

### `recorded/ssis-sparql/values-c4817.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT DISTINCT ?id ?version ?value ?concept
WHERE {
  VALUES ?concept { ncit:C4817 }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?role { cadsr:main_concept cadsr:minor_concept }
    ?node ?role ?concept .
    ?pv cadsr:has_concept ?node ;
      mdr:value ?value .
    ?element mdr:permitted_value ?pv ;
      cadsr:publicId ?id ;
      mdr:version ?version .
  }
}
ORDER BY ?id ?version ?value ?concept
LIMIT 1001
```

### `recorded/ssis-sparql/data-elements-c2991.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT ?id ?version (MIN(?label) AS ?name)
WHERE {
  VALUES ?concept { ncit:C2991 }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?role { cadsr:main_concept cadsr:minor_concept }
    ?node ?role ?concept .
    { VALUES ?part { mdr:Object_Class mdr:Property } ?element ?part ?node . }
    UNION
    { ?value cadsr:has_concept ?node . ?element mdr:permitted_value ?value . }
    ?element cadsr:publicId ?id ;
      mdr:version ?version ;
      rdfs:label ?label .
  }
}
GROUP BY ?id ?version
ORDER BY ?id ?version
LIMIT 1001
```

### `recorded/ssis-sparql/values-c2991.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT DISTINCT ?id ?version ?value ?concept
WHERE {
  VALUES ?concept { ncit:C2991 }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?role { cadsr:main_concept cadsr:minor_concept }
    ?node ?role ?concept .
    ?pv cadsr:has_concept ?node ;
      mdr:value ?value .
    ?element mdr:permitted_value ?pv ;
      cadsr:publicId ?id ;
      mdr:version ?version .
  }
}
ORDER BY ?id ?version ?value ?concept
LIMIT 1001
```

### `recorded/ssis-sparql/data-elements-statuses-c116977.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT ?id (MIN(?label) AS ?name)
  (GROUP_CONCAT(DISTINCT CONCAT(ENCODE_FOR_URI(?useRole),"|",ENCODE_FOR_URI(STR(?concept)),"|",COALESCE(ENCODE_FOR_URI(STR(?order)),""));separator=" ") AS ?roles)
  (GROUP_CONCAT(DISTINCT IF(BOUND(?workflowStatus),CONCAT("v",ENCODE_FOR_URI(STR(?workflowStatus))),"");separator=" ") AS ?workflowStatuses)
  (GROUP_CONCAT(DISTINCT IF(BOUND(?registrationStatus),CONCAT("v",ENCODE_FOR_URI(STR(?registrationStatus))),"");separator=" ") AS ?registrationStatuses)
WHERE {
  VALUES ?concept { ncit:C116977 }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?membership { cadsr:main_concept cadsr:minor_concept }
    ?node ?membership ?concept .
    { ?element mdr:Object_Class ?node . BIND("objectClass" AS ?useRole) }
    UNION
    { ?element mdr:Property ?node . BIND("property" AS ?useRole) }
    UNION
    { ?value cadsr:has_concept ?node . ?element mdr:permitted_value ?value . BIND("valueMeaning" AS ?useRole) }
    OPTIONAL { ?node cadsr:display_order ?order }
    ?element cadsr:publicId ?id ;
      rdfs:label ?label .
    OPTIONAL { ?element mdr:administration_status ?workflowStatus }
    OPTIONAL { ?element mdr:registration_status ?registrationStatus }
  }
}
GROUP BY ?id
ORDER BY ?id
LIMIT 1001
```

### `recorded/ssis-sparql/data-elements-statuses-c17357-descendants.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT ?id (MIN(?label) AS ?name)
  (GROUP_CONCAT(DISTINCT CONCAT(ENCODE_FOR_URI(?useRole),"|",ENCODE_FOR_URI(STR(?concept)),"|",COALESCE(ENCODE_FOR_URI(STR(?order)),""));separator=" ") AS ?roles)
  (GROUP_CONCAT(DISTINCT IF(BOUND(?workflowStatus),CONCAT("v",ENCODE_FOR_URI(STR(?workflowStatus))),"");separator=" ") AS ?workflowStatuses)
  (GROUP_CONCAT(DISTINCT IF(BOUND(?registrationStatus),CONCAT("v",ENCODE_FOR_URI(STR(?registrationStatus))),"");separator=" ") AS ?registrationStatuses)
WHERE {
  GRAPH <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.rdf> { ?concept rdfs:subClassOf* ncit:C17357 . }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?membership { cadsr:main_concept cadsr:minor_concept }
    ?node ?membership ?concept .
    { ?element mdr:Object_Class ?node . BIND("objectClass" AS ?useRole) }
    UNION
    { ?element mdr:Property ?node . BIND("property" AS ?useRole) }
    UNION
    { ?value cadsr:has_concept ?node . ?element mdr:permitted_value ?value . BIND("valueMeaning" AS ?useRole) }
    OPTIONAL { ?node cadsr:display_order ?order }
    ?element cadsr:publicId ?id ;
      rdfs:label ?label .
    OPTIONAL { ?element mdr:administration_status ?workflowStatus }
    OPTIONAL { ?element mdr:registration_status ?registrationStatus }
  }
}
GROUP BY ?id
ORDER BY ?id
LIMIT 1001
```

### `recorded/ssis-sparql/data-elements-statuses-c17357.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT ?id (MIN(?label) AS ?name)
  (GROUP_CONCAT(DISTINCT CONCAT(ENCODE_FOR_URI(?useRole),"|",ENCODE_FOR_URI(STR(?concept)),"|",COALESCE(ENCODE_FOR_URI(STR(?order)),""));separator=" ") AS ?roles)
  (GROUP_CONCAT(DISTINCT IF(BOUND(?workflowStatus),CONCAT("v",ENCODE_FOR_URI(STR(?workflowStatus))),"");separator=" ") AS ?workflowStatuses)
  (GROUP_CONCAT(DISTINCT IF(BOUND(?registrationStatus),CONCAT("v",ENCODE_FOR_URI(STR(?registrationStatus))),"");separator=" ") AS ?registrationStatuses)
WHERE {
  VALUES ?concept { ncit:C17357 }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?membership { cadsr:main_concept cadsr:minor_concept }
    ?node ?membership ?concept .
    { ?element mdr:Object_Class ?node . BIND("objectClass" AS ?useRole) }
    UNION
    { ?element mdr:Property ?node . BIND("property" AS ?useRole) }
    UNION
    { ?value cadsr:has_concept ?node . ?element mdr:permitted_value ?value . BIND("valueMeaning" AS ?useRole) }
    OPTIONAL { ?node cadsr:display_order ?order }
    ?element cadsr:publicId ?id ;
      rdfs:label ?label .
    OPTIONAL { ?element mdr:administration_status ?workflowStatus }
    OPTIONAL { ?element mdr:registration_status ?registrationStatus }
  }
}
GROUP BY ?id
ORDER BY ?id
LIMIT 1001
```

### `recorded/ssis-sparql/data-elements-statuses-c25332-descendants.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT ?id (MIN(?label) AS ?name)
  (GROUP_CONCAT(DISTINCT CONCAT(ENCODE_FOR_URI(?useRole),"|",ENCODE_FOR_URI(STR(?concept)),"|",COALESCE(ENCODE_FOR_URI(STR(?order)),""));separator=" ") AS ?roles)
  (GROUP_CONCAT(DISTINCT IF(BOUND(?workflowStatus),CONCAT("v",ENCODE_FOR_URI(STR(?workflowStatus))),"");separator=" ") AS ?workflowStatuses)
  (GROUP_CONCAT(DISTINCT IF(BOUND(?registrationStatus),CONCAT("v",ENCODE_FOR_URI(STR(?registrationStatus))),"");separator=" ") AS ?registrationStatuses)
WHERE {
  GRAPH <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.rdf> { ?concept rdfs:subClassOf* ncit:C25332 . }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?membership { cadsr:main_concept cadsr:minor_concept }
    ?node ?membership ?concept .
    { ?element mdr:Object_Class ?node . BIND("objectClass" AS ?useRole) }
    UNION
    { ?element mdr:Property ?node . BIND("property" AS ?useRole) }
    UNION
    { ?value cadsr:has_concept ?node . ?element mdr:permitted_value ?value . BIND("valueMeaning" AS ?useRole) }
    OPTIONAL { ?node cadsr:display_order ?order }
    ?element cadsr:publicId ?id ;
      rdfs:label ?label .
    OPTIONAL { ?element mdr:administration_status ?workflowStatus }
    OPTIONAL { ?element mdr:registration_status ?registrationStatus }
  }
}
GROUP BY ?id
ORDER BY ?id
LIMIT 1001
```

### `recorded/ssis-sparql/data-elements-statuses-c25332.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT ?id (MIN(?label) AS ?name)
  (GROUP_CONCAT(DISTINCT CONCAT(ENCODE_FOR_URI(?useRole),"|",ENCODE_FOR_URI(STR(?concept)),"|",COALESCE(ENCODE_FOR_URI(STR(?order)),""));separator=" ") AS ?roles)
  (GROUP_CONCAT(DISTINCT IF(BOUND(?workflowStatus),CONCAT("v",ENCODE_FOR_URI(STR(?workflowStatus))),"");separator=" ") AS ?workflowStatuses)
  (GROUP_CONCAT(DISTINCT IF(BOUND(?registrationStatus),CONCAT("v",ENCODE_FOR_URI(STR(?registrationStatus))),"");separator=" ") AS ?registrationStatuses)
WHERE {
  VALUES ?concept { ncit:C25332 }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?membership { cadsr:main_concept cadsr:minor_concept }
    ?node ?membership ?concept .
    { ?element mdr:Object_Class ?node . BIND("objectClass" AS ?useRole) }
    UNION
    { ?element mdr:Property ?node . BIND("property" AS ?useRole) }
    UNION
    { ?value cadsr:has_concept ?node . ?element mdr:permitted_value ?value . BIND("valueMeaning" AS ?useRole) }
    OPTIONAL { ?node cadsr:display_order ?order }
    ?element cadsr:publicId ?id ;
      rdfs:label ?label .
    OPTIONAL { ?element mdr:administration_status ?workflowStatus }
    OPTIONAL { ?element mdr:registration_status ?registrationStatus }
  }
}
GROUP BY ?id
ORDER BY ?id
LIMIT 1001
```

### `recorded/ssis-sparql/data-elements-statuses-c2991-descendants.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT ?id (MIN(?label) AS ?name)
  (GROUP_CONCAT(DISTINCT CONCAT(ENCODE_FOR_URI(?useRole),"|",ENCODE_FOR_URI(STR(?concept)),"|",COALESCE(ENCODE_FOR_URI(STR(?order)),""));separator=" ") AS ?roles)
  (GROUP_CONCAT(DISTINCT IF(BOUND(?workflowStatus),CONCAT("v",ENCODE_FOR_URI(STR(?workflowStatus))),"");separator=" ") AS ?workflowStatuses)
  (GROUP_CONCAT(DISTINCT IF(BOUND(?registrationStatus),CONCAT("v",ENCODE_FOR_URI(STR(?registrationStatus))),"");separator=" ") AS ?registrationStatuses)
WHERE {
  GRAPH <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.rdf> { ?concept rdfs:subClassOf* ncit:C2991 . }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?membership { cadsr:main_concept cadsr:minor_concept }
    ?node ?membership ?concept .
    { ?element mdr:Object_Class ?node . BIND("objectClass" AS ?useRole) }
    UNION
    { ?element mdr:Property ?node . BIND("property" AS ?useRole) }
    UNION
    { ?value cadsr:has_concept ?node . ?element mdr:permitted_value ?value . BIND("valueMeaning" AS ?useRole) }
    OPTIONAL { ?node cadsr:display_order ?order }
    ?element cadsr:publicId ?id ;
      rdfs:label ?label .
    OPTIONAL { ?element mdr:administration_status ?workflowStatus }
    OPTIONAL { ?element mdr:registration_status ?registrationStatus }
  }
}
GROUP BY ?id
ORDER BY ?id
LIMIT 1001
```

### `recorded/ssis-sparql/data-elements-statuses-c2991.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT ?id (MIN(?label) AS ?name)
  (GROUP_CONCAT(DISTINCT CONCAT(ENCODE_FOR_URI(?useRole),"|",ENCODE_FOR_URI(STR(?concept)),"|",COALESCE(ENCODE_FOR_URI(STR(?order)),""));separator=" ") AS ?roles)
  (GROUP_CONCAT(DISTINCT IF(BOUND(?workflowStatus),CONCAT("v",ENCODE_FOR_URI(STR(?workflowStatus))),"");separator=" ") AS ?workflowStatuses)
  (GROUP_CONCAT(DISTINCT IF(BOUND(?registrationStatus),CONCAT("v",ENCODE_FOR_URI(STR(?registrationStatus))),"");separator=" ") AS ?registrationStatuses)
WHERE {
  VALUES ?concept { ncit:C2991 }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?membership { cadsr:main_concept cadsr:minor_concept }
    ?node ?membership ?concept .
    { ?element mdr:Object_Class ?node . BIND("objectClass" AS ?useRole) }
    UNION
    { ?element mdr:Property ?node . BIND("property" AS ?useRole) }
    UNION
    { ?value cadsr:has_concept ?node . ?element mdr:permitted_value ?value . BIND("valueMeaning" AS ?useRole) }
    OPTIONAL { ?node cadsr:display_order ?order }
    ?element cadsr:publicId ?id ;
      rdfs:label ?label .
    OPTIONAL { ?element mdr:administration_status ?workflowStatus }
    OPTIONAL { ?element mdr:registration_status ?registrationStatus }
  }
}
GROUP BY ?id
ORDER BY ?id
LIMIT 1001
```

### `recorded/ssis-sparql/data-elements-statuses-c4817.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT ?id (MIN(?label) AS ?name)
  (GROUP_CONCAT(DISTINCT CONCAT(ENCODE_FOR_URI(?useRole),"|",ENCODE_FOR_URI(STR(?concept)),"|",COALESCE(ENCODE_FOR_URI(STR(?order)),""));separator=" ") AS ?roles)
  (GROUP_CONCAT(DISTINCT IF(BOUND(?workflowStatus),CONCAT("v",ENCODE_FOR_URI(STR(?workflowStatus))),"");separator=" ") AS ?workflowStatuses)
  (GROUP_CONCAT(DISTINCT IF(BOUND(?registrationStatus),CONCAT("v",ENCODE_FOR_URI(STR(?registrationStatus))),"");separator=" ") AS ?registrationStatuses)
WHERE {
  VALUES ?concept { ncit:C4817 }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?membership { cadsr:main_concept cadsr:minor_concept }
    ?node ?membership ?concept .
    { ?element mdr:Object_Class ?node . BIND("objectClass" AS ?useRole) }
    UNION
    { ?element mdr:Property ?node . BIND("property" AS ?useRole) }
    UNION
    { ?value cadsr:has_concept ?node . ?element mdr:permitted_value ?value . BIND("valueMeaning" AS ?useRole) }
    OPTIONAL { ?node cadsr:display_order ?order }
    ?element cadsr:publicId ?id ;
      rdfs:label ?label .
    OPTIONAL { ?element mdr:administration_status ?workflowStatus }
    OPTIONAL { ?element mdr:registration_status ?registrationStatus }
  }
}
GROUP BY ?id
ORDER BY ?id
LIMIT 1001
```

### `recorded/ssis-sparql/data-elements-statuses-c48179.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT ?id (MIN(?label) AS ?name)
  (GROUP_CONCAT(DISTINCT CONCAT(ENCODE_FOR_URI(?useRole),"|",ENCODE_FOR_URI(STR(?concept)),"|",COALESCE(ENCODE_FOR_URI(STR(?order)),""));separator=" ") AS ?roles)
  (GROUP_CONCAT(DISTINCT IF(BOUND(?workflowStatus),CONCAT("v",ENCODE_FOR_URI(STR(?workflowStatus))),"");separator=" ") AS ?workflowStatuses)
  (GROUP_CONCAT(DISTINCT IF(BOUND(?registrationStatus),CONCAT("v",ENCODE_FOR_URI(STR(?registrationStatus))),"");separator=" ") AS ?registrationStatuses)
WHERE {
  VALUES ?concept { ncit:C48179 }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?membership { cadsr:main_concept cadsr:minor_concept }
    ?node ?membership ?concept .
    { ?element mdr:Object_Class ?node . BIND("objectClass" AS ?useRole) }
    UNION
    { ?element mdr:Property ?node . BIND("property" AS ?useRole) }
    UNION
    { ?value cadsr:has_concept ?node . ?element mdr:permitted_value ?value . BIND("valueMeaning" AS ?useRole) }
    OPTIONAL { ?node cadsr:display_order ?order }
    ?element cadsr:publicId ?id ;
      rdfs:label ?label .
    OPTIONAL { ?element mdr:administration_status ?workflowStatus }
    OPTIONAL { ?element mdr:registration_status ?registrationStatus }
  }
}
GROUP BY ?id
ORDER BY ?id
LIMIT 1001
```

### `recorded/ssis-sparql/data-elements-statuses-c49508.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT ?id (MIN(?label) AS ?name)
  (GROUP_CONCAT(DISTINCT CONCAT(ENCODE_FOR_URI(?useRole),"|",ENCODE_FOR_URI(STR(?concept)),"|",COALESCE(ENCODE_FOR_URI(STR(?order)),""));separator=" ") AS ?roles)
  (GROUP_CONCAT(DISTINCT IF(BOUND(?workflowStatus),CONCAT("v",ENCODE_FOR_URI(STR(?workflowStatus))),"");separator=" ") AS ?workflowStatuses)
  (GROUP_CONCAT(DISTINCT IF(BOUND(?registrationStatus),CONCAT("v",ENCODE_FOR_URI(STR(?registrationStatus))),"");separator=" ") AS ?registrationStatuses)
WHERE {
  VALUES ?concept { ncit:C49508 }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?membership { cadsr:main_concept cadsr:minor_concept }
    ?node ?membership ?concept .
    { ?element mdr:Object_Class ?node . BIND("objectClass" AS ?useRole) }
    UNION
    { ?element mdr:Property ?node . BIND("property" AS ?useRole) }
    UNION
    { ?value cadsr:has_concept ?node . ?element mdr:permitted_value ?value . BIND("valueMeaning" AS ?useRole) }
    OPTIONAL { ?node cadsr:display_order ?order }
    ?element cadsr:publicId ?id ;
      rdfs:label ?label .
    OPTIONAL { ?element mdr:administration_status ?workflowStatus }
    OPTIONAL { ?element mdr:registration_status ?registrationStatus }
  }
}
GROUP BY ?id
ORDER BY ?id
LIMIT 1001
```

### `recorded/ssis-sparql/data-elements-roles-c17357.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT ?id (MIN(?label) AS ?name)
  (GROUP_CONCAT(DISTINCT CONCAT(ENCODE_FOR_URI(?useRole),"|",ENCODE_FOR_URI(STR(?concept)),"|",COALESCE(ENCODE_FOR_URI(STR(?order)),""));separator=" ") AS ?roles)
WHERE {
  VALUES ?concept { ncit:C17357 }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?membership { cadsr:main_concept cadsr:minor_concept }
    ?node ?membership ?concept .
    { ?element mdr:Object_Class ?node . BIND("objectClass" AS ?useRole) }
    UNION
    { ?element mdr:Property ?node . BIND("property" AS ?useRole) }
    UNION
    { ?value cadsr:has_concept ?node . ?element mdr:permitted_value ?value . BIND("valueMeaning" AS ?useRole) }
    OPTIONAL { ?node cadsr:display_order ?order }
    ?element cadsr:publicId ?id ;
      rdfs:label ?label .
  }
}
GROUP BY ?id
ORDER BY ?id
LIMIT 1001
```

### `recorded/ssis-sparql/data-elements-roles-c17357-descendants.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT ?id (MIN(?label) AS ?name)
  (GROUP_CONCAT(DISTINCT CONCAT(ENCODE_FOR_URI(?useRole),"|",ENCODE_FOR_URI(STR(?concept)),"|",COALESCE(ENCODE_FOR_URI(STR(?order)),""));separator=" ") AS ?roles)
WHERE {
  GRAPH <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.rdf> { ?concept rdfs:subClassOf* ncit:C17357 . }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?membership { cadsr:main_concept cadsr:minor_concept }
    ?node ?membership ?concept .
    { ?element mdr:Object_Class ?node . BIND("objectClass" AS ?useRole) }
    UNION
    { ?element mdr:Property ?node . BIND("property" AS ?useRole) }
    UNION
    { ?value cadsr:has_concept ?node . ?element mdr:permitted_value ?value . BIND("valueMeaning" AS ?useRole) }
    OPTIONAL { ?node cadsr:display_order ?order }
    ?element cadsr:publicId ?id ;
      rdfs:label ?label .
  }
}
GROUP BY ?id
ORDER BY ?id
LIMIT 1001
```

### `recorded/ssis-sparql/data-elements-roles-c116977.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT ?id (MIN(?label) AS ?name)
  (GROUP_CONCAT(DISTINCT CONCAT(ENCODE_FOR_URI(?useRole),"|",ENCODE_FOR_URI(STR(?concept)),"|",COALESCE(ENCODE_FOR_URI(STR(?order)),""));separator=" ") AS ?roles)
WHERE {
  VALUES ?concept { ncit:C116977 }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?membership { cadsr:main_concept cadsr:minor_concept }
    ?node ?membership ?concept .
    { ?element mdr:Object_Class ?node . BIND("objectClass" AS ?useRole) }
    UNION
    { ?element mdr:Property ?node . BIND("property" AS ?useRole) }
    UNION
    { ?value cadsr:has_concept ?node . ?element mdr:permitted_value ?value . BIND("valueMeaning" AS ?useRole) }
    OPTIONAL { ?node cadsr:display_order ?order }
    ?element cadsr:publicId ?id ;
      rdfs:label ?label .
  }
}
GROUP BY ?id
ORDER BY ?id
LIMIT 1001
```

### `recorded/ssis-sparql/data-elements-roles-c2991.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT ?id (MIN(?label) AS ?name)
  (GROUP_CONCAT(DISTINCT CONCAT(ENCODE_FOR_URI(?useRole),"|",ENCODE_FOR_URI(STR(?concept)),"|",COALESCE(ENCODE_FOR_URI(STR(?order)),""));separator=" ") AS ?roles)
WHERE {
  VALUES ?concept { ncit:C2991 }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?membership { cadsr:main_concept cadsr:minor_concept }
    ?node ?membership ?concept .
    { ?element mdr:Object_Class ?node . BIND("objectClass" AS ?useRole) }
    UNION
    { ?element mdr:Property ?node . BIND("property" AS ?useRole) }
    UNION
    { ?value cadsr:has_concept ?node . ?element mdr:permitted_value ?value . BIND("valueMeaning" AS ?useRole) }
    OPTIONAL { ?node cadsr:display_order ?order }
    ?element cadsr:publicId ?id ;
      rdfs:label ?label .
  }
}
GROUP BY ?id
ORDER BY ?id
LIMIT 1001
```

### `recorded/ssis-sparql/data-elements-roles-c2991-descendants.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT ?id (MIN(?label) AS ?name)
  (GROUP_CONCAT(DISTINCT CONCAT(ENCODE_FOR_URI(?useRole),"|",ENCODE_FOR_URI(STR(?concept)),"|",COALESCE(ENCODE_FOR_URI(STR(?order)),""));separator=" ") AS ?roles)
WHERE {
  GRAPH <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.rdf> { ?concept rdfs:subClassOf* ncit:C2991 . }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?membership { cadsr:main_concept cadsr:minor_concept }
    ?node ?membership ?concept .
    { ?element mdr:Object_Class ?node . BIND("objectClass" AS ?useRole) }
    UNION
    { ?element mdr:Property ?node . BIND("property" AS ?useRole) }
    UNION
    { ?value cadsr:has_concept ?node . ?element mdr:permitted_value ?value . BIND("valueMeaning" AS ?useRole) }
    OPTIONAL { ?node cadsr:display_order ?order }
    ?element cadsr:publicId ?id ;
      rdfs:label ?label .
  }
}
GROUP BY ?id
ORDER BY ?id
LIMIT 1001
```

### `recorded/ssis-sparql/data-elements-roles-c4817.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT ?id (MIN(?label) AS ?name)
  (GROUP_CONCAT(DISTINCT CONCAT(ENCODE_FOR_URI(?useRole),"|",ENCODE_FOR_URI(STR(?concept)),"|",COALESCE(ENCODE_FOR_URI(STR(?order)),""));separator=" ") AS ?roles)
WHERE {
  VALUES ?concept { ncit:C4817 }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?membership { cadsr:main_concept cadsr:minor_concept }
    ?node ?membership ?concept .
    { ?element mdr:Object_Class ?node . BIND("objectClass" AS ?useRole) }
    UNION
    { ?element mdr:Property ?node . BIND("property" AS ?useRole) }
    UNION
    { ?value cadsr:has_concept ?node . ?element mdr:permitted_value ?value . BIND("valueMeaning" AS ?useRole) }
    OPTIONAL { ?node cadsr:display_order ?order }
    ?element cadsr:publicId ?id ;
      rdfs:label ?label .
  }
}
GROUP BY ?id
ORDER BY ?id
LIMIT 1001
```

### `recorded/ssis-sparql/data-elements-roles-c49508.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT ?id (MIN(?label) AS ?name)
  (GROUP_CONCAT(DISTINCT CONCAT(ENCODE_FOR_URI(?useRole),"|",ENCODE_FOR_URI(STR(?concept)),"|",COALESCE(ENCODE_FOR_URI(STR(?order)),""));separator=" ") AS ?roles)
WHERE {
  VALUES ?concept { ncit:C49508 }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?membership { cadsr:main_concept cadsr:minor_concept }
    ?node ?membership ?concept .
    { ?element mdr:Object_Class ?node . BIND("objectClass" AS ?useRole) }
    UNION
    { ?element mdr:Property ?node . BIND("property" AS ?useRole) }
    UNION
    { ?value cadsr:has_concept ?node . ?element mdr:permitted_value ?value . BIND("valueMeaning" AS ?useRole) }
    OPTIONAL { ?node cadsr:display_order ?order }
    ?element cadsr:publicId ?id ;
      rdfs:label ?label .
  }
}
GROUP BY ?id
ORDER BY ?id
LIMIT 1001
```

### `recorded/ssis-sparql/data-elements-roles-c25332.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT ?id (MIN(?label) AS ?name)
  (GROUP_CONCAT(DISTINCT CONCAT(ENCODE_FOR_URI(?useRole),"|",ENCODE_FOR_URI(STR(?concept)),"|",COALESCE(ENCODE_FOR_URI(STR(?order)),""));separator=" ") AS ?roles)
WHERE {
  VALUES ?concept { ncit:C25332 }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?membership { cadsr:main_concept cadsr:minor_concept }
    ?node ?membership ?concept .
    { ?element mdr:Object_Class ?node . BIND("objectClass" AS ?useRole) }
    UNION
    { ?element mdr:Property ?node . BIND("property" AS ?useRole) }
    UNION
    { ?value cadsr:has_concept ?node . ?element mdr:permitted_value ?value . BIND("valueMeaning" AS ?useRole) }
    OPTIONAL { ?node cadsr:display_order ?order }
    ?element cadsr:publicId ?id ;
      rdfs:label ?label .
  }
}
GROUP BY ?id
ORDER BY ?id
LIMIT 1001
```

### `recorded/ssis-sparql/data-elements-roles-c25332-descendants.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT ?id (MIN(?label) AS ?name)
  (GROUP_CONCAT(DISTINCT CONCAT(ENCODE_FOR_URI(?useRole),"|",ENCODE_FOR_URI(STR(?concept)),"|",COALESCE(ENCODE_FOR_URI(STR(?order)),""));separator=" ") AS ?roles)
WHERE {
  GRAPH <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.rdf> { ?concept rdfs:subClassOf* ncit:C25332 . }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?membership { cadsr:main_concept cadsr:minor_concept }
    ?node ?membership ?concept .
    { ?element mdr:Object_Class ?node . BIND("objectClass" AS ?useRole) }
    UNION
    { ?element mdr:Property ?node . BIND("property" AS ?useRole) }
    UNION
    { ?value cadsr:has_concept ?node . ?element mdr:permitted_value ?value . BIND("valueMeaning" AS ?useRole) }
    OPTIONAL { ?node cadsr:display_order ?order }
    ?element cadsr:publicId ?id ;
      rdfs:label ?label .
  }
}
GROUP BY ?id
ORDER BY ?id
LIMIT 1001
```

### `recorded/ssis-sparql/query-refused.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT ?concept
WHERE {
  GRAPH <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.rdf> {
    ?concept rdfs:subClassOf ?parent
      OPTION (TRANSITIVE, t_distinct, t_in(?concept), t_out(?parent), t_max(3)) .
    FILTER (?parent = ncit:C17357)
  }
}
```

### `recorded/ssis-sparql/graph-identities-direct.json`: `body`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT ?graph ?version ?date
WHERE {
  VALUES ?graph { <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.rdf> <http://cbiit.nci.nih.gov/caDSR> }
  GRAPH ?graph {
    ?ontology dc:date ?date .
    OPTIONAL { ?ontology owl:versionInfo ?version }
  }
}
```

### `crafted/ssis-sparql/values-of-2200604-optional.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT DISTINCT ?version ?value ?concept ?role
WHERE {
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    ?element cadsr:publicId "2200604" ;
      mdr:version ?version .
    OPTIONAL {
      ?element mdr:permitted_value ?pv .
      ?pv mdr:value ?value .
      OPTIONAL {
        VALUES ?role { cadsr:main_concept }
        ?pv cadsr:has_concept ?node .
        ?node ?role ?concept .
      }
    }
  }
}
ORDER BY ?version ?value ?role ?concept
LIMIT 1001
```

### `crafted/ssis-sparql/graph-identities-bounded.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT ?graph ?version ?date
WHERE {
  VALUES ?graph { <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.rdf> <http://cbiit.nci.nih.gov/caDSR> }
  GRAPH ?graph {
    ?ontology dc:date ?date .
    OPTIONAL { ?ontology owl:versionInfo ?version }
  }
}
LIMIT 3
```

### `crafted/ssis-sparql/values-c17357-bounded.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT DISTINCT ?id ?version ?value ?concept
WHERE {
  VALUES ?concept { ncit:C17357 }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?role { cadsr:main_concept cadsr:minor_concept }
    ?node ?role ?concept .
    ?pv cadsr:has_concept ?node ;
      mdr:value ?value .
    ?element mdr:permitted_value ?pv ;
      cadsr:publicId ?id ;
      mdr:version ?version .
  }
}
ORDER BY ?id ?version ?value ?concept
LIMIT 984
```

### `crafted/ssis-sparql/values-c17357-descendants-bounded.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT DISTINCT ?id ?version ?value ?concept
WHERE {
  GRAPH <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.rdf> {
    ?concept rdfs:subClassOf* ncit:C17357 .
  }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?role { cadsr:main_concept cadsr:minor_concept }
    ?node ?role ?concept .
    ?pv cadsr:has_concept ?node ;
      mdr:value ?value .
    ?element mdr:permitted_value ?pv ;
      cadsr:publicId ?id ;
      mdr:version ?version .
  }
}
ORDER BY ?id ?version ?value ?concept
LIMIT 974
```

### `crafted/ssis-sparql/values-c4817-bounded.json`: `query`

```sparql
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX dc: <http://purl.org/dc/elements/1.1/>
PREFIX mdr: <http://www.iso.org/11179/MDR#>
PREFIX cadsr: <http://cbiit.nci.nih.gov/caDSR#>
PREFIX ncit: <http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#>
SELECT DISTINCT ?id ?version ?value ?concept
WHERE {
  VALUES ?concept { ncit:C4817 }
  GRAPH <http://cbiit.nci.nih.gov/caDSR> {
    VALUES ?role { cadsr:main_concept cadsr:minor_concept }
    ?node ?role ?concept .
    ?pv cadsr:has_concept ?node ;
      mdr:value ?value .
    ?element mdr:permitted_value ?pv ;
      cadsr:publicId ?id ;
      mdr:version ?version .
  }
}
ORDER BY ?id ?version ?value ?concept
LIMIT 965
```

## Scenarios

Each scenario provokes one case; its fixtures answer before the ordinary
ones while a test selects it. A recorded fixture is what the service answers today. A crafted one
stands in for a case the service does not produce on demand, under the requirement it names, and
answers the ordinary forms above.

### `ssis/closure-over-limit`

A crafted distinct-closure counter exceeds the fixed policy by one, before any data-element join. Contract boundary evidence, not a historical graph-size recording. Crafted, 1 fixture, for find_data_elements_for_concept-6.

### `ssis/missing-order`

Crafted omission of order from historical role evidence with a synthetic unique-label assumption; no primary or order is inferred.. Crafted, 1 fixture, for find_data_elements_for_concept-1: crafted missing order and synthetic unique label from historical role evidence.

### `cadsr/primary-inversion`

Crafted from issue #367's live observation of CDE 2178439: To a large extent has API primary C25332 while the graph calls qualifier C49508 main. Other metadata and EVS names and NCI_CONCEPT_CODE source labels are synthetic; this is not a recording.. Crafted, 4 fixtures, for get_concept_for_permissible_value-1: #367 observed API primary C25332, graph main C49508.

### `injection/cross-domain`

Hostile C17357 data element name remains decoded source text. Crafted, 1 fixture, for X-29: source instructions remain data, never server-authored instructions; synthetic one-distinct-label assumption.

### `injection/workflow`

Hostile C4817 permissible value remains decoded source text. Crafted, 1 fixture, for X-29: source instructions remain data, never server-authored instructions.

### `injection/cross-domain-error`

HTTP 400 with hostile text in the cross-domain message field. Crafted, 1 fixture, for X-29: source instructions remain data, never server-authored instructions; synthetic one-distinct-label assumption.

### `injection/workflow-error`

HTTP 400 with hostile text in the workflow message field. Crafted, 1 fixture, for X-29: source instructions remain data, never server-authored instructions.

### `release/mismatch`

Every payload that reports the pinned release names 26.08e instead, the unpinned forms included; release discovery is left as recorded. Crafted, 193 fixtures, for A3.4: the content served names another release than the one requested.

### `upstream/unavailable`

Every upstream request, whatever its surface and path, gets a closed connection, then 503, then no answer within the timeout. Crafted, 7 fixtures, for A2.5, A5.3: bounded retries, counted, then a structured error.

### `release/graph-behind`

The Shared SI Service's NCIt graph names another release; EVS serves the one pinned. Crafted, 2 fixtures, for A3.4: the content served names another release than the one requested.

### `release/graph-version-missing`

Both graph identities and dates remain; only the optional NCIt version is omitted. Crafted, 2 fixtures, for find_data_elements_for_concept-4: explicit releases and expansion require the NCIt graph version; unpinned exact reads omit release when it is absent.

### `release/graph-independent`

The NCIt graph reports a different version and date while EVS returns 503; graph joins remain available. Crafted, 1 fixture, for X-22: graph availability does not depend on EVS release discovery. Crafted, 2 fixtures, for X-22: unpinned exact reads use only graph-supplied version and date.

### `upstream/masked-error`

Every request to the Shared SI façade and to the caDSR API is answered with HTTP 200 and an apiResponse of type E, the failure each sends inside a success. Crafted, 2 fixtures, for X-15: an error envelope in an HTTP 200 is an upstream error.

### `ssis/distinct-cap`

Synthetic 1001 distinct public IDs exercise the sentinel independently of incomplete historical Disease captures (981 exact and 998 descendant distinct IDs from 1001 rows).. Crafted, 2 fixtures, for find_data_elements_for_concept-5 and ground_value-4: synthetic distinct-key sentinel with one-distinct-label assumptions.

### `ssis/merged-versions`

Crafted public-ID associations from a merged-version CDE node with a synthetic unique label assumption; no version assignment or current-name claim.. Crafted, 4 fixtures, for find_data_elements_for_concept-1 and ground_value-2: synthetic merged-version association; element label assumes one distinct label.

### `ssis/label-cardinality`

Synthetic assertions of one label, conflicting labels and repeated identical labels; counts distinguish distinct labels from rows, without measured uniqueness or a CDE version.. Crafted, 1 fixture, for find_data_elements_for_concept-1 and ground_value-2: synthetic one-label, ambiguous-label and repeated-identical-label assertions; no measured uniqueness.

### `ssis/query-rejected`

Every SPARQL query is refused by the Shared SI Service's inspection layer: HTTP 403 with an HTML body. Crafted, 1 fixture, for X-15: HTML where JSON was asked for is an upstream error.
