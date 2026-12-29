import java.io.StringReader;
import java.nio.file.*;
import java.util.*;

import org.apache.jena.graph.*;
import org.apache.jena.rdf.model.*;
import org.apache.jena.riot.*;
import org.apache.jena.sparql.util.IsoMatcher;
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
                    Graph got = graph(new Rules.Engine(Rules.readRules(rules, List.of(), Rules.DEFAULT_BASE),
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
        return new Rules.Engine(Rules.readRules(m, Arrays.stream(sets).map(s -> m.createResource("http://example.org/" + s)).toList(), "http://example.org/base/"),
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

        gives("rdfs:member is a property like any other", rule("r", "", "CONSTRUCT { ?s :m ?o } WHERE { ?s <http://www.w3.org/2000/01/rdf-schema#member> ?o }"),
            ":bag a rdf:Bag ; rdf:_1 :x . :other rdfs:member :y .", ":other :m :y .");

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
        fails("two namespaces for a prefix", failure, "more than one sh:namespace",
            ":more sh:declare [ sh:prefix \"ex\" ; sh:namespace \"http://one/\"^^xsd:anyURI , \"http://two/\"^^xsd:anyURI ] . "
            + rule("r", "sh:prefixes :prefixes, :more ;", "CONSTRUCT { ?s ex:q ?o } WHERE { ?s :p ?o }"), data);
        fails("two prefixes for a namespace", failure, "more than one sh:prefix",
            ":more sh:declare [ sh:prefix \"ex\", \"eg\" ; sh:namespace \"http://one/\"^^xsd:anyURI ] . "
            + rule("r", "sh:prefixes :prefixes, :more ;", copy), data);
        fails("a layer that is not a number", failure, "bad value", rule("r", "sh:layer \"first\" ;", copy), data);
        fails("a rule set that never settles", failure, "still inferring", rule("r", "", "CONSTRUCT { ?s :p [] } WHERE { ?s :p ?o }"), data);
        fails("a reifier taken from the data", failure, "also a node of the data",
            rule("r", "", "CONSTRUCT { ?s :q ?o . ?o rdf:reifies <<( ?s :q ?o )>> } WHERE { ?s :p ?o }"), data);

        fails("a reifier that is the subject of its own triple", failure, "also a node of the data",
            rule("r", "", "CONSTRUCT { :new :q ?o . :new rdf:reifies <<( :new :q ?o )>> } WHERE { ?s :p ?o }"), data);
        fails("a reifier that only the base graph mentions", failure, "also a node of the data",
            rule("r", "", "CONSTRUCT { ?s :q ?o . ?s rdf:reifies <<( :x :y ?o )>> } WHERE { ?s :p ?o }"), data);
        fails("a reifier inside a triple term of the base graph", failure, "also a node of the data",
            rule("r", "", "CONSTRUCT { ?s :q ?o ~ :d } WHERE { ?s :p ?o }"), data + " :x :says <<( :y :z :d )>> .");
        String reifies = rule("r1", "", "CONSTRUCT { ?s :q ?o ~ :d } WHERE { ?s :p ?o }");
        fails("a reifier that another rule describes", failure, "also a node of the data",
            reifies + rule("r2", "", "CONSTRUCT { :d a :Contribution ; :role ?o } WHERE { ?s :p ?o }"), data);
        fails("a reifier inside a triple term", failure, "also a node of the data",
            reifies + rule("r2", "", "CONSTRUCT { :x :says <<( :y :z :d )>> } WHERE { ?s :p ?o }"), data);
        fails("a reifier in a statement about the data", failure, "also a node of the data",
            reifies + rule("r2", "", "CONSTRUCT { :e rdf:reifies <<( :y :z :d )>> } WHERE { ?s :p ?o }"), data);

        String fromBase = rule("r1", "", copy) + ":prefixes sh:declare [ sh:prefix \"g\" ; sh:namespace \"urn:graph:\"^^xsd:anyURI ] .";
        for (String g : List.of("g:base", "<urn:graph:base>", "?g"))
            gives("the base graph as " + g, fromBase + rule("r2", "sh:layer 1 ;", "CONSTRUCT { ?s :z ?x } WHERE { GRAPH " + g + " { ?s ?x ?o } }"),
                data, ":a :q :b ; :z :p .");
        gives("a relative IRI in a query", rule("r", "", "CONSTRUCT { ?s :q <foo> } WHERE { ?s :p ?o }"), data, ":a :q <http://example.org/base/foo> .");

        skolem();
        provenance(copy, data);
        now();
        files(sets);
    }

    /** Everything written for the rules, with blank nodes replaced. */
    static List<String> written(String rules, String data) {
        Rules.Result result = Rules.skolemize(run(rules, data), "urn:skolem:");
        List<String> lines = new ArrayList<>(Rules.outputLines(result, result.byRule().keySet(), true));
        lines.addAll(Rules.provenanceLines(result));
        return lines;
    }

    /** A rule that infers just these triples. */
    static String template(String triples) { return rule("r", "sh:runOnce true ;", "CONSTRUCT { " + triples + " } WHERE {}"); }

    static void skolem() {
        String once = "sh:runOnce true ;";
        Map<String, String[]> cases = new LinkedHashMap<>();
        cases.put("in a template", new String[] { rule("r", once, "CONSTRUCT { ?s :q [ :r ?o ] } WHERE { ?s :p ?o }"), ":a :p :b, :c ." });
        cases.put("from BNODE()", new String[] { rule("r", once, "CONSTRUCT { ?s :q ?b } WHERE { ?s :p ?o BIND(BNODE() AS ?b) }"), ":a :p :b, :c ." });
        cases.put("as a reifier", new String[] { rule("r", once, "CONSTRUCT { ?s :z ?o {| :from :f |} } WHERE { ?s :p ?o }"), ":a :p :b, :c ." });
        cases.put("in a triple term", new String[] { rule("r", once, "CONSTRUCT { ?s :says <<( _:x :z ?o )>> } WHERE { ?s :p ?o }"), ":a :p :b, :c ." });
        cases.put("alike but from different rules", new String[] {
            rule("r1", once, "CONSTRUCT { [] :is :x } WHERE {}") + rule("r2", once, "CONSTRUCT { [] :is :x } WHERE {}"), "" });
        cases.put("in a ring", new String[] { template("_:a :p _:b . _:b :p _:c . _:c :p _:d . _:d :p _:a ."), "" });
        cases.put("in rings of different sizes", new String[] { template(
            "_:a :p _:b . _:b :p _:c . _:c :p _:a . _:d :p _:e . _:e :p _:f . _:f :p _:g . _:g :p _:d . _:h :p _:i . _:i :p _:j . _:j :p _:h ."), "" });
        StringBuilder many = new StringBuilder();
        for (int i = 0; i < 2000; i++) many.append("_:hub :p [] . [] :p :b . ");
        cases.put("alike, in large numbers", new String[] { template(many.toString()), "" });
        cases.forEach((name, c) -> {
            List<String> first = written(c[0], c[1]);
            check("blank nodes " + name + ": none left", first.stream().noneMatch(l -> l.contains("_:")), "found one");
            for (int i = 0; i < 5; i++)
                if (!first.equals(written(c[0], c[1]))) { check("blank nodes " + name + ": the same every time", false, "differs"); return; }
            check("blank nodes " + name + ": the same every time", true, "");
            // Replacing the IRIs with blank nodes again must give back what was
            // inferred. (Graph.isIsomorphicWith doesn't look inside triple terms.)
            Rules.Result raw = run(c[0], c[1]);
            Map<Node, Node> back = new HashMap<>();
            Set<Triple> undone = new HashSet<>();
            for (Triple t : Rules.skolemize(raw, "urn:skolem:").inferred()) {
                skolemIris(t, back);
                undone.add(Skolemizer.replace(t, back));
            }
            Set<Node> before = new HashSet<>();
            raw.inferred().forEach(t -> Skolemizer.collectBlanks(t, before));
            check("blank nodes " + name + ": none merged", back.size() == before.size() && undone.size() == raw.inferred().size(),
                before.size() + " became " + back.size());
            if (before.size() < 100)
                check("blank nodes " + name + ": same graph", IsoMatcher.isomorphic(graph(undone), graph(raw.inferred())), "differs");
        });

        // Renamed in the output but not in the data files, they would no longer
        // be the same nodes, so what is inferred about them would be lost.
        String[][] fromData = {
            { "as a subject", "CONSTRUCT { ?s :q ?o } WHERE { ?s :p ?o }", "[] :p :b ." },
            { "as an object", "CONSTRUCT { ?s :q ?o } WHERE { ?s :p ?o }", ":a :p [] ." },
            { "in an inferred triple term", "CONSTRUCT { :a :says <<( :y :z ?s )>> } WHERE { ?s :p ?o }", "[] :p :b ." },
            { "in a triple term of the data", "CONSTRUCT { ?b :q :c } WHERE { ?s :says ?t BIND(OBJECT(?t) AS ?b) }", ":a :says <<( :y :z _:b )>> ." },
            { "as the source of a triple", "CONSTRUCT { ?k :label ?l ~ :d {| :from ?row |} } WHERE { ?row :key ?k ; :text ?l }", "[] :key :a ; :text \"A\" ." } };
        for (String[] c : fromData)
            try { written(rule("r", "", c[1]), c[2]); check("a blank node of the data " + c[0] + " is refused", false, "should have failed"); }
            catch (Rules.Failure e) { check("a blank node of the data " + c[0] + " is refused", e instanceof Rules.Unsupported
                && e.getMessage().contains("blank node of the data") && e.getMessage().contains("http://example.org/r"), e.getMessage()); }
        check("rules may read the blank nodes of the data", written(rule("r", "", "CONSTRUCT { ?k :label ?l } WHERE { ?row :key ?k ; :text ?l }"),
            "[] :key :a ; :text \"A\" .").get(0).equals("<http://example.org/a> <http://example.org/label> \"A\" ."), "wrong");

        // The order that the blank nodes come in must not matter either.
        List<String> edges = new ArrayList<>(List.of("_:a :p _:b .", "_:b :p _:a .", "_:b :p _:c .", "_:c :p _:b .", "_:c :p _:a .",
            "_:a :p _:c .", "_:d :p _:e .", "_:e :p _:d .", "_:a :p :x .", "_:d :p :x ."));
        List<String> expected = written(template(String.join(" ", edges)), "");
        boolean same = true;
        for (int i = 0; i < 20; i++) {
            Collections.shuffle(edges, new Random(i));
            same &= expected.equals(written(template(String.join(" ", edges)), ""));
        }
        check("blank nodes do not depend on the order of the data", same, "differs");

        StringBuilder clique = new StringBuilder();
        for (int i = 0; i < 12; i++) for (int j = 0; j < 12; j++) if (i != j) clique.append("_:n" + i + " :p _:n" + j + " . ");
        try { written(template(clique.toString()), ""); check("hopeless symmetry is an error", false, "should have failed"); }
        catch (Rules.Failure e) { check("hopeless symmetry is an error", e.getMessage().contains("alike"), e.getMessage()); }
        try {
            written("[] a sh:SPARQLRule ; sh:runOnce true ; sh:construct \"CONSTRUCT { [] :q 1 } WHERE {}\" .", "");
            check("a rule without an IRI may not infer blank nodes", false, "should have failed");
        } catch (Rules.Failure e) { check("a rule without an IRI may not infer blank nodes", e.getMessage().contains("needs an IRI"), e.getMessage()); }
    }

    static void skolemIris(Triple t, Map<Node, Node> into) {
        for (Node n : List.of(t.getSubject(), t.getObject())) {
            if (n.isTripleTerm()) skolemIris(n.getTriple(), into);
            else if (n.isURI() && n.getURI().startsWith("urn:skolem:")) into.computeIfAbsent(n, k -> NodeFactory.createBlankNode());
        }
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
        nested("a nested annotation", "?s :q ?o ~ ?d {| :from [ :record ?s ; :path (1 [ :field 7 ]) ] |}", 1);
        nested("annotations that share a blank node", "?s :q ?o {| :from _:n |} ; :z ?o {| :from _:n |} . _:n :field 7", 2);
        nested("an annotation with a node of the data", "?s :q _:n {| :from _:n |} . _:n :field [ :is 7 ]", 3);
        nested("an annotation with a node that only the statement mentions", "?d rdf:reifies <<( ?s :q _:n )>> ; :from _:n . _:n :field 7", 1);
        fails("an annotation with the subject of its own statement", Rules.Failure.class, "annotated triple",
            rule("r", "sh:runOnce true ;", "CONSTRUCT { _:n :q ?o {| :from _:n |} } WHERE { ?s :p ?o }"), data);
        check("provenance is the same every time", lines.equals(Rules.provenanceLines(run(rules, data))), "differs");
    }

    /** The data file must get this many triples, the provenance the rest, and neither may have loose ends. */
    static void nested(String name, String template, int inData) {
        String rules = rule("r", "sh:runOnce true ;", "CONSTRUCT { " + template + " } WHERE { ?s :p ?o BIND(:d AS ?d) }");
        Rules.Result result = Rules.skolemize(run(rules, ":a :p :b ."), "urn:skolem:");
        List<String> out = Rules.outputLines(result, result.byRule().keySet(), true), provenance = Rules.provenanceLines(result);
        check(name + ": the data", out.size() == inData, out.toString());
        Set<String> all = new HashSet<>(Rules.outputLines(result, result.byRule().keySet(), false)), kept = new HashSet<>(provenance);
        kept.addAll(out);
        check(name + ": nothing lost", kept.containsAll(all), all.toString());
        check(name + ": in one file only", out.stream().noneMatch(provenance::contains), provenance.toString());
        // A rule's reason is recorded for the data, not for the annotations.
        check(name + ": source rules", provenance.stream().filter(l -> l.contains("sourceRule")).count() == inData, provenance.toString());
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

    static String[] with(String[] args, String... more) {
        String[] all = Arrays.copyOf(args, args.length + more.length);
        System.arraycopy(more, 0, all, args.length, more.length);
        return all;
    }

    /** Run the command line without its progress messages. */
    static void quietly(String... args) throws Exception {
        java.io.PrintStream err = System.err;
        System.setErr(new java.io.PrintStream(java.io.OutputStream.nullOutputStream()));
        try { Rules.run(args); } finally { System.setErr(err); }
    }

    static void collides(String name, String[] common, String... outputs) throws Exception {
        try { quietly(with(common, outputs)); check("outputs collide: " + name, false, "should have failed"); }
        catch (Rules.Failure e) { check("outputs collide: " + name, e.getMessage().contains("two outputs"), e.getMessage()); }
    }

    static void files(String sets) throws Exception {
        Path dir = Files.createTempDirectory("rules-test");
        try {
            Path rules = dir.resolve("rules.ttl"), data = dir.resolve("data.ttl"), out = dir.resolve("out");
            Files.writeString(rules, PREFIXES + DECLARE + sets);
            Files.writeString(data, PREFIXES + ":a :p :b .");
            String[] args = { "--rules", rules.toString(), "--data", data.toString(), "--out-dir", out.toString(),
                "--rule-set", "http://example.org/one", "--rule-set", "http://example.org/two", "--provenance", out.resolve("p.nt").toString() };
            quietly(args);
            check("one file per rule set", Files.readString(out.resolve("one.ttl")).contains("example.org/q")
                && Files.readString(out.resolve("two.ttl")).contains("example.org/z"), "");
            try (var list = Files.list(out)) { check("no temporary files left", list.count() == 3, ""); }
            Path plain = Files.createFile(dir.resolve("plain"));
            check("outputs have the usual permissions", Files.getPosixFilePermissions(out.resolve("one.ttl")).equals(Files.getPosixFilePermissions(plain)),
                "" + Files.getPosixFilePermissions(out.resolve("one.ttl")));

            String[] common = { "--rules", rules.toString(), "--data", data.toString() };
            Path link = Files.createSymbolicLink(dir.resolve("link"), out);
            String one = out.resolve("one.ttl").toString();
            collides("the same path", common, "--out", one, "--provenance", one);
            collides("another spelling", common, "--out", one, "--provenance", out + "/../out/./one.ttl");
            collides("a symbolic link", common, "--out", one, "--provenance", link.resolve("one.ttl").toString());
            collides("a rule set's file", common, "--out-dir", out.toString(), "--rule-set", "http://example.org/one", "--provenance", one);
            check("a collision leaves the files alone", Files.readString(out.resolve("one.ttl")).contains("example.org/q"), "");

            Path relative = dir.resolve("relative.ttl"), relativeData = dir.resolve("relative-data.ttl"), got = dir.resolve("got.nt"), why = dir.resolve("why.nt");
            Files.writeString(relative, PREFIXES + "<#r> a sh:SPARQLRule ; sh:runOnce true ; sh:construct \"CONSTRUCT { ?s <q> [] } WHERE { ?s ?p ?o }\" .");
            Files.writeString(relativeData, "<s> <p> <o> .");
            String[] options = { "--rules", relative.toString(), "--data", relativeData.toString(), "--out", got.toString(), "--provenance", why.toString() };
            quietly(options);
            check("the default base and prefix", Files.readString(got).matches("<" + Rules.DEFAULT_BASE + "s> <" + Rules.DEFAULT_BASE + "q> <"
                + Rules.DEFAULT_SKOLEM_PREFIX + "[0-9a-f]{64}> \\.\n"), Files.readString(got));
            quietly(with(options, "--base", "http://example.org/x/", "--skolem-prefix", "urn:sk:"));
            check("--base and --skolem-prefix", Files.readString(got).matches("<http://example.org/x/s> <http://example.org/x/q> <urn:sk:[0-9a-f]{64}> \\.\n"), Files.readString(got));
            check("--base applies to the rules file", Files.readString(why).contains("<http://example.org/x/#r>"), Files.readString(why));
            for (String option : List.of("--base", "--skolem-prefix"))
                try { quietly(with(options, option, "x/")); check(option + " must be absolute", false, "should have failed"); }
                catch (IllegalArgumentException e) { check(option + " must be absolute", e.getMessage().contains("absolute"), e.getMessage()); }
        } finally {
            try (var walk = Files.walk(dir)) { for (Path f : walk.sorted(Comparator.reverseOrder()).toList()) Files.delete(f); }
        }
    }
}
