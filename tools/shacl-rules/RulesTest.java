import java.io.StringReader;
import java.nio.file.*;
import java.util.*;

import org.apache.jena.graph.*;
import org.apache.jena.rdf.model.*;
import org.apache.jena.riot.*;
import org.apache.jena.vocabulary.RDF;

/**
 * Tests Rules.java: the W3C SHACL 1.2 inference-rules suite, then our own
 * cases. Usage: RulesTest W3C-SUITE-DIR. Exits 1 if anything is wrong.
 */
public class RulesTest {

    static final String MF = "http://www.w3.org/2001/sw/DataAccess/tests/test-manifest#";
    static final String SHT = "http://www.w3.org/ns/shacl-test#";

    /**
     * The W3C tests within the runner's subset. Any other test may be refused
     * as unsupported, but may not give a wrong result.
     */
    static final Set<String> MUST_PASS = Set.of(
        "base-graph", "global-symmetric", "layers-decimal", "layers-example", "same-order",
        "rdfs-domain-1", "rdfs-domain-2", "rdfs-range-1", "rdfs-range-2", "rdfs-subclass-1", "rdfs-subproperty-1");

    static int failures = 0, checks = 0;

    static void check(String name, boolean ok, String detail) {
        checks++;
        if (!ok) { failures++; System.out.println("FAIL " + name + ": " + detail); }
    }

    public static void main(String[] args) throws Exception {
        w3c(Path.of(args[0]));
        ours();
        System.out.printf("%d checks, %d failed%n", checks, failures);
        System.exit(failures == 0 ? 0 : 1);
    }

    // ---- The W3C suite -----------------------------------------------------

    static void w3c(Path dir) throws Exception {
        Set<String> passed = new TreeSet<>(), refused = new TreeSet<>(), validation = new TreeSet<>();
        Deque<String> manifests = new ArrayDeque<>(List.of(dir.resolve("manifest.ttl").toUri().toString()));
        while (!manifests.isEmpty()) {
            Model m = RDFDataMgr.loadModel(manifests.pop());
            m.listObjectsOfProperty(p(MF, "include")).forEach(n -> manifests.add(n.asResource().getURI()));
            for (Resource test : m.listSubjectsWithProperty(p(MF, "action")).toList()) {
                String name = Rules.shortName(test);
                if (test.hasProperty(RDF.type, m.createResource(SHT + "Validate"))) { validation.add(name); continue; }
                Resource action = test.getPropertyResourceValue(p(MF, "action"));
                RDFNode expected = test.getProperty(p(MF, "result")).getObject();
                boolean wantsFailure = expected.equals(m.createResource(SHT + "Failure"));
                try {
                    Model rules = load(action, "shapesGraph");
                    Graph got = graph(new Rules.Engine(Rules.readRules(rules, List.of()),
                        byTerm(load(action, "dataGraph")), 100, false).run().inferred());
                    boolean ok = !wantsFailure && got.isIsomorphicWith(expectedGraph(expected));
                    check("w3c " + name, ok, wantsFailure ? "should have failed" : "wrong triples: " + got);
                    if (ok) passed.add(name);
                } catch (Rules.Unsupported e) {
                    refused.add(name);
                } catch (Rules.Failure e) {
                    check("w3c " + name, wantsFailure, e.getMessage());
                    if (wantsFailure) passed.add(name);
                }
            }
        }
        for (String name : MUST_PASS) check("w3c " + name, passed.contains(name), "must pass, but did not");
        System.out.println("W3C suite: " + passed.size() + " passed " + passed);
        System.out.println("  " + refused.size() + " refused as unsupported " + refused);
        System.out.println("  " + validation.size() + " validation tests, not for a rules engine");
    }

    static Property p(String ns, String name) { return ResourceFactory.createProperty(ns + name); }

    static Model load(Resource action, String which) {
        return RDFDataMgr.loadModel(action.getPropertyResourceValue(p(SHT, which)).getURI());
    }

    /** A list of (s p o) lists, or a file of triples. */
    static Graph expectedGraph(RDFNode expected) {
        if (!expected.canAs(RDFList.class)) return RDFDataMgr.loadGraph(expected.asResource().getURI());
        Set<Triple> triples = new HashSet<>();
        for (RDFNode n : expected.as(RDFList.class).asJavaList()) {
            List<RDFNode> t = n.as(RDFList.class).asJavaList();
            triples.add(Triple.create(t.get(0).asNode(), t.get(1).asNode(), t.get(2).asNode()));
        }
        return graph(triples);
    }

    /** As the runner loads data: a Model's own graph would treat 1 and 01 as equal. */
    static Graph byTerm(Model model) { return graph(model.getGraph().stream().collect(java.util.stream.Collectors.toSet())); }

    static Graph graph(Set<Triple> triples) {
        Graph g = GraphMemFactory.createDefaultGraphSameTerm();
        triples.forEach(g::add);
        return g;
    }

    // ---- Our own cases -----------------------------------------------------

    static final String PREFIXES = """
        PREFIX sh: <http://www.w3.org/ns/shacl#>
        PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>
        PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
        PREFIX owl: <http://www.w3.org/2002/07/owl#>
        PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>
        PREFIX dct: <http://purl.org/dc/terms/>
        PREFIX : <http://example.org/>
        """;
    static final String DECLARE = """
        :prefixes sh:declare [ sh:prefix "" ; sh:namespace "http://example.org/"^^xsd:anyURI ] ,
          [ sh:prefix "rdf" ; sh:namespace "http://www.w3.org/1999/02/22-rdf-syntax-ns#"^^xsd:anyURI ] .
        """;

    static Model turtle(String body) {
        Model m = ModelFactory.createDefaultModel();
        RDFParser.create().source(new StringReader(PREFIXES + body)).lang(Lang.TURTLE).parse(m);
        return m;
    }

    static String rule(String name, String extra, String query) {
        return ":" + name + " a sh:SPARQLRule ; " + extra + " sh:construct \"\"\"" + query + "\"\"\" .\n";
    }

    static Rules.Result run(String rules, String data, String... sets) {
        Model m = turtle(DECLARE + rules);
        return new Rules.Engine(Rules.readRules(m, Arrays.stream(sets).map(s -> m.createResource("http://example.org/" + s)).toList()),
            byTerm(turtle(data)), 20, false).run();
    }

    static void gives(String name, String rules, String data, String expected, String... sets) {
        try {
            Graph got = graph(run(rules, data, sets).inferred());
            check(name, got.isIsomorphicWith(turtle(expected).getGraph()), "got " + got);
        } catch (Rules.Failure e) { check(name, false, e.getMessage()); }
    }

    /** The rules must be refused with a message containing the given text. */
    static void fails(String name, Class<?> type, String text, String rules, String data) {
        try {
            Rules.provenanceLines(run(rules, data));
            check(name, false, "should have failed");
        } catch (Rules.Failure e) {
            check(name, e.getClass() == type && e.getMessage().contains(text), e.getClass().getSimpleName() + ": " + e.getMessage());
        }
    }

    static void ours() throws Exception {
        String copy = "CONSTRUCT { ?s :q ?o } WHERE { ?s :p ?o }", data = ":a :p :b .";
        Class<?> failure = Rules.Failure.class, unsupported = Rules.Unsupported.class;

        gives("a triple already in the data is not inferred", rule("r", "", copy), data + " :a :q :b .", "");
        gives("terms are compared, not values", rule("r", "", "CONSTRUCT { :a :p 1 } WHERE {}"), ":a :p 01 .", ":a :p 1 .");
        gives("other properties of a rule are ignored", rule("r", "rdfs:label \"x\" ; dct:source :m ;", copy), data, ":a :q :b .");
        gives("a deactivated rule does not run", rule("r", "sh:deactivated true ;", copy), data, "");
        gives("a later layer sees an earlier one, even with a lower order",
            rule("r1", "sh:layer 1 ; sh:order 5 ;", copy)
            + rule("r2", "sh:layer 2 ; sh:runOnce true ;", "CONSTRUCT { ?s :z ?o } WHERE { ?s :q ?o }"), data, ":a :q :b ; :z :b .");
        gives("a run-once rule runs before the others of its layer, once",
            rule("r1", "", copy) + rule("r2", "sh:runOnce true ;", "CONSTRUCT { ?s :z ?o } WHERE { ?s :q ?o }"), data, ":a :q :b .");
        gives("prefixes follow owl:imports", """
            :more owl:imports :prefixes .
            """ + rule("r", "sh:prefixes :more ;", copy), data, ":a :q :b .");
        gives("backslashes reach the regex", rule("r", "", "CONSTRUCT { ?s :q ?t } WHERE { ?s :p ?o BIND(REPLACE(?o, \\\"^\\\\\\\\s+|[\\\\\\\\s.]+$\\\", \\\"\\\") AS ?t) }"),
            ":a :p \"  x y. \" .", ":a :q \"x y\" .");

        String sets = rule("r1", "", copy) + rule("r2", "", "CONSTRUCT { ?s :z ?o } WHERE { ?s :p ?o }")
            + ":one a sh:RuleSet ; sh:hasRule :r1 . :two a sh:RuleSet ; sh:hasRule :r2 . :both a sh:RuleSet ; sh:includesRuleSet :one, :two .";
        gives("a rule set runs only its rules", sets, data, ":a :q :b .", "one");
        gives("a rule set includes others", sets, data, ":a :q :b ; :z :b .", "both");
        try { run(sets, data, "none"); check("an unknown rule set fails", false, "should have failed"); }
        catch (Rules.Failure e) { check("an unknown rule set fails", e.getMessage().contains("no such rule set"), e.getMessage()); }

        fails("shape rules", unsupported, "sh:rule", ":S a sh:NodeShape ; sh:rule :r . " + rule("r", "", copy), data);
        fails("triple rules", unsupported, "not a sh:SPARQLRule", ":r a sh:TripleRule ; :x :y .", data);
        fails("an unknown rule type in a rule set", unsupported, "not a sh:SPARQLRule", ":s a sh:RuleSet ; sh:hasRule :r . :r a :Other .", data);
        fails("an unknown sh: property", unsupported, "sh:runAfter", rule("r", "sh:runAfter :x ;", copy), data);
        fails("temporary triples", unsupported, "tempTriple", rule("r", "", "CONSTRUCT { ?s <http://www.w3.org/ns/shacl#tempTriple> true } WHERE { ?s :p ?o }"), data);
        fails("FROM", unsupported, "FROM", rule("r", "", "CONSTRUCT { ?s :q ?o } FROM <http://example.org/g> WHERE { ?s :p ?o }"), data);
        fails("Jena-only syntax", failure, "bad sh:construct", rule("r", "", "CONSTRUCT { ?s :q ?t } WHERE { ?s :p ?o LET (?t := ?o) }"), data);
        fails("a SELECT", failure, "not a CONSTRUCT", rule("r", "", "SELECT * WHERE { ?s :p ?o }"), data);
        fails("two queries", failure, "exactly one", rule("r", "sh:construct \"CONSTRUCT {} WHERE {}\" ;", copy), data);
        fails("two layers", failure, "more than one sh:layer", rule("r", "sh:layer 1, 2 ;", copy), data);
        fails("a layer that is not a number", failure, "bad value", rule("r", "sh:layer \"first\" ;", copy), data);
        fails("a rule set that never settles", failure, "still inferring", rule("r", "", "CONSTRUCT { ?s :p [] } WHERE { ?s :p ?o }"), data);
        fails("provenance of a blank node", failure, "blank node", rule("r", "sh:runOnce true ;", "CONSTRUCT { ?s :q [] } WHERE { ?s :p ?o }"), data);
        fails("a reifier taken from the data", failure, "also a node of the data",
            rule("r", "", "CONSTRUCT { ?s :q ?o . ?o rdf:reifies <<( ?s :q ?o )>> } WHERE { ?s :p ?o }"), data);

        provenance(copy, data);
        now();
        files(sets);
    }

    static void provenance(String copy, String data) {
        String rules = rule("r1", "", copy) + rule("r2", "sh:layer 1 ;", copy)
            + rule("r3", "", "CONSTRUCT { ?s :z ?o ~ :d {| :from :field |} } WHERE { ?s :p ?o }");
        Rules.Result result = run(rules, data);
        List<String> lines = Rules.provenanceLines(result);
        Model m = turtle(String.join("\n", lines));
        Property source = p(Rules.SH, "sourceRule");
        check("every rule that infers a triple is recorded", m.listStatements(null, source, (RDFNode) null).toList().size() == 3, lines.toString());
        check("a rule's own annotation goes with the provenance", m.contains(m.createResource("http://example.org/d"), m.createProperty("http://example.org/from")), lines.toString());
        check("annotations are left out of the data", Rules.outputLines(result, result.byRule().keySet(), true).size() == 2, "" + Rules.outputLines(result, result.byRule().keySet(), true));
        check("without provenance, annotations stay with the data", Rules.outputLines(result, result.byRule().keySet(), false).size() == 4, "");
        check("provenance is the same every time", lines.equals(Rules.provenanceLines(run(rules, data))), "differs");
    }

    /** The spec: NOW() is the same in all the rules of one execution. */
    static void now() {
        String slow = rule("r1", "", "CONSTRUCT { :a :now ?t } WHERE { BIND(NOW() AS ?t) }");
        Rules.Result result = run(slow + rule("r2", "sh:layer 1 ;", "CONSTRUCT { :b :now ?t } WHERE { BIND(NOW() AS ?t) }")
            + rule("r3", "sh:layer 2 ;", "CONSTRUCT { :c :now ?t } WHERE { BIND(NOW() AS ?t) }"), "");
        Set<Node> times = new HashSet<>();
        result.inferred().forEach(t -> times.add(t.getObject()));
        check("NOW() does not change", result.inferred().size() == 3 && times.size() == 1, times.toString());
    }

    static void files(String sets) throws Exception {
        Path dir = Files.createTempDirectory("rules-test");
        try {
            Path rules = dir.resolve("rules.ttl"), data = dir.resolve("data.ttl"), out = dir.resolve("out");
            Files.writeString(rules, PREFIXES + DECLARE + sets);
            Files.writeString(data, PREFIXES + ":a :p :b .");
            String[] args = { "--rules", rules.toString(), "--data", data.toString(), "--out-dir", out.toString(),
                "--rule-set", "http://example.org/one", "--rule-set", "http://example.org/two", "--provenance", out.resolve("p.nt").toString() };
            java.io.PrintStream err = System.err;
            System.setErr(new java.io.PrintStream(java.io.OutputStream.nullOutputStream()));
            try { Rules.run(args); } finally { System.setErr(err); }
            check("one file per rule set", Files.readString(out.resolve("one.ttl")).contains("example.org/q")
                && Files.readString(out.resolve("two.ttl")).contains("example.org/z"), "");
            try (var list = Files.list(out)) { check("no temporary files left", list.count() == 3, ""); }
        } finally {
            try (var walk = Files.walk(dir)) { for (Path f : walk.sorted(Comparator.reverseOrder()).toList()) Files.delete(f); }
        }
    }
}
