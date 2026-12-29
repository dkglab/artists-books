import java.io.BufferedWriter;
import java.io.IOException;
import java.math.BigDecimal;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.file.attribute.PosixFilePermissions;
import java.util.*;
import java.util.function.Consumer;
import java.util.stream.Collectors;

import org.apache.jena.atlas.logging.LogCtl;
import org.apache.jena.datatypes.xsd.XSDDatatype;
import org.apache.jena.graph.*;
import org.apache.jena.graph.impl.GraphBase;
import org.apache.jena.irix.IRIException;
import org.apache.jena.irix.IRIx;
import org.apache.jena.query.*;
import org.apache.jena.rdf.model.*;
import org.apache.jena.riot.RDFDataMgr;
import org.apache.jena.riot.out.NodeFmtLib;
import org.apache.jena.sparql.ARQConstants;
import org.apache.jena.sparql.core.*;
import org.apache.jena.sparql.exec.QueryExec;
import org.apache.jena.sparql.util.NodeFactoryExtra;
import org.apache.jena.util.iterator.ExtendedIterator;
import org.apache.jena.vocabulary.OWL;
import org.apache.jena.vocabulary.RDF;
import org.apache.jena.vocabulary.RDFS;

/**
 * Runs SHACL 1.2 Inference Rules over RDF files, recording which rule produced
 * each triple. See README.md for usage and for the subset of the spec it covers.
 *
 * The subset is global sh:SPARQLRules. Whatever falls outside it is refused
 * with an Unsupported error, never skipped: a skipped rule would be missing
 * data that nothing reports.
 */
public class Rules {

    static final String SH = "http://www.w3.org/ns/shacl#";
    static final String BASE_GRAPH = "urn:graph:base";
    static final String DERIVATION = "https://dkglab.github.io/ns/artists-books/derivation/";
    static final String DEFAULT_BASE = "https://dkglab.github.io/ns/artists-books/";
    /** The path that RDF 1.2 Concepts recommends for IRIs that replace blank nodes. */
    static final String DEFAULT_SKOLEM_PREFIX = "https://dkglab.github.io/.well-known/genid/";
    static final Node REIFIES = NodeFactory.createURI(RDF.uri + "reifies");
    static final Node SOURCE_RULE = NodeFactory.createURI(SH + "sourceRule");
    static final Node TEMP_TRIPLE = NodeFactory.createURI(SH + "tempTriple");

    /** The sh: properties a rule or rule set may have. Any other is refused. */
    static final Set<String> RULE_PROPERTIES =
        Set.of("construct", "prefixes", "declare", "layer", "order", "runOnce", "deactivated");
    static final Set<String> RULE_SET_PROPERTIES = Set.of("hasRule", "includesRuleSet");

    /** The rules or the run are in error: the spec's "failure". */
    static class Failure extends RuntimeException {
        private static final long serialVersionUID = 1;
        Failure(String message) { super(message); }
    }

    /** Valid SHACL, as far as we know, that this runner does not implement. */
    static class Unsupported extends Failure {
        private static final long serialVersionUID = 1;
        Unsupported(String message) { super("not supported: " + message); }
    }

    record Rule(Resource node, Query query, BigDecimal layer, BigDecimal order, boolean runOnce) {}

    /**
     * What each rule inferred. A triple may have been inferred by several.
     * blanks are the blank nodes in the inferred triples, or the IRIs that have
     * replaced them. inBase are those of them, and of the inferred reifiers,
     * that the base graph also mentions.
     */
    record Result(Map<Resource, Set<Triple>> byRule, Set<Node> blanks, Set<Node> inBase) {
        Set<Triple> inferred() {
            Set<Triple> all = new HashSet<>();
            byRule.values().forEach(all::addAll);
            return all;
        }
    }

    // ---- Reading the rules graph -------------------------------------------

    static Property sh(String name) { return ResourceFactory.createProperty(SH + name); }

    /** The rules of the given rule sets, or every rule in the graph if none is given. */
    static List<Rule> readRules(Model model, Collection<Resource> ruleSets, String baseIri) {
        checkVocabulary(model);
        Set<Resource> nodes = ruleSets.isEmpty()
            ? allRules(model)
            : ruleSets.stream().flatMap(s -> members(model, s).stream())
                      .collect(Collectors.toCollection(LinkedHashSet::new));
        List<Rule> rules = new ArrayList<>();
        for (Resource node : nodes)
            if (!flag(node, "deactivated")) rules.add(readRule(node, baseIri));
        rules.sort(Comparator.comparing(r -> r.node().toString()));
        return rules;
    }

    /** Refuse, anywhere in the graph, what would otherwise be ignored. */
    static void checkVocabulary(Model model) {
        for (String p : List.of("rule", "condition", "expectedPredicate", "ruleProcessor"))
            if (model.contains(null, sh(p))) throw new Unsupported("sh:" + p);
        for (Resource type : withSubclasses(model, "SPARQLRuleTemplate"))
            if (model.contains(null, RDF.type, type)) throw new Unsupported("SPARQL rule templates");
        for (Resource rule : allRules(model)) checkProperties(rule, RULE_PROPERTIES);
        for (Resource set : instances(model, "RuleSet")) checkProperties(set, RULE_SET_PROPERTIES);
    }

    static void checkProperties(Resource node, Set<String> known) {
        for (Statement s : node.listProperties().toList()) {
            Property p = s.getPredicate();
            if (p.getNameSpace().equals(SH) && !known.contains(p.getLocalName()))
                throw new Unsupported("sh:" + p.getLocalName() + " at " + node);
        }
    }

    static Set<Resource> withSubclasses(Model model, String shClass) {
        Set<Resource> classes = new LinkedHashSet<>();
        Deque<Resource> todo = new ArrayDeque<>(List.of(model.createResource(SH + shClass)));
        while (!todo.isEmpty()) {
            Resource c = todo.pop();
            if (classes.add(c)) todo.addAll(model.listSubjectsWithProperty(RDFS.subClassOf, c).toList());
        }
        return classes;
    }

    static Set<Resource> instances(Model model, String shClass) {
        Set<Resource> found = new LinkedHashSet<>();
        for (Resource c : withSubclasses(model, shClass))
            found.addAll(model.listSubjectsWithProperty(RDF.type, c).toList());
        return found;
    }

    /** Everything in the graph that is a rule by its type, its query or its rule set. */
    static Set<Resource> allRules(Model model) {
        Set<Resource> found = new LinkedHashSet<>(instances(model, "Rule"));
        found.addAll(instances(model, "SPARQLRule"));
        found.addAll(instances(model, "TripleRule"));
        found.addAll(model.listSubjectsWithProperty(sh("construct")).toList());
        for (RDFNode n : model.listObjectsOfProperty(sh("hasRule")).toList()) {
            if (!n.isResource()) throw new Failure("sh:hasRule value is not a rule: " + n);
            found.add(n.asResource());
        }
        return found;
    }

    /** The rules of a rule set and, transitively, of those it includes. */
    static Set<Resource> members(Model model, Resource ruleSet) {
        Set<Resource> rules = new LinkedHashSet<>();
        Set<Resource> seen = new HashSet<>();
        Set<Resource> known = instances(model, "RuleSet");
        Deque<Resource> todo = new ArrayDeque<>(List.of(ruleSet));
        while (!todo.isEmpty()) {
            Resource set = todo.pop();
            if (!seen.add(set)) continue;
            if (!known.contains(set)) throw new Failure("no such rule set: " + set);
            for (Statement s : set.listProperties(sh("hasRule")).toList()) rules.add(s.getResource());
            for (Statement s : set.listProperties(sh("includesRuleSet")).toList()) todo.add(s.getResource());
        }
        return rules;
    }

    static Rule readRule(Resource node, String baseIri) {
        Model model = node.getModel();
        if (withSubclasses(model, "SPARQLRule").stream().noneMatch(t -> node.hasProperty(RDF.type, t)))
            throw new Unsupported("rule " + node + ", which is not a sh:SPARQLRule");
        List<Statement> bodies = node.listProperties(sh("construct")).toList();
        if (bodies.size() != 1)
            throw new Failure(node + " must have exactly one sh:construct, not " + bodies.size());
        Literal body = literal(bodies.get(0), XSDDatatype.XSDstring);
        Query query;
        try {
            // Standard SPARQL 1.2, not Jena's own extensions, so that the rules
            // keep working in another engine. Without a base IRI, Jena would
            // use the directory it was started in.
            query = QueryFactory.create(prefixes(node) + body.getLexicalForm(), baseIri, Syntax.syntaxSPARQL_12);
        } catch (QueryException e) {
            throw new Failure("bad sh:construct in " + node + ": " + e.getMessage());
        }
        if (!query.isConstructType() || query.isConstructQuad())
            throw new Failure("the sh:construct of " + node + " is not a CONSTRUCT of triples");
        if (query.hasDatasetDescription())
            throw new Unsupported("FROM in the sh:construct of " + node);
        return new Rule(node, query, number(node, "layer"), number(node, "order"), flag(node, "runOnce"));
    }

    static Literal literal(Statement s, XSDDatatype... types) {
        if (s.getObject().isLiteral())
            for (XSDDatatype t : types)
                if (t.equals(s.getLiteral().getDatatype()) && t.isValid(s.getLiteral().getLexicalForm()))
                    return s.getLiteral();
        throw new Failure("bad value for " + s.getPredicate() + " at " + s.getSubject() + ": " + s.getObject());
    }

    /** The one value of a property that may have at most one, or null. */
    static Literal single(Resource node, String property, XSDDatatype... types) {
        List<Statement> values = node.listProperties(sh(property)).toList();
        if (values.size() > 1) throw new Failure(node + " has more than one sh:" + property);
        return values.isEmpty() ? null : literal(values.get(0), types);
    }

    static BigDecimal number(Resource node, String property) {
        Literal value = single(node, property, XSDDatatype.XSDinteger, XSDDatatype.XSDdecimal);
        // Stripped so that 1 and 1.0, which the spec makes equal, are equal keys.
        return value == null ? BigDecimal.ZERO : new BigDecimal(value.getLexicalForm().trim()).stripTrailingZeros();
    }

    static boolean flag(Resource node, String property) {
        Literal value = single(node, property, XSDDatatype.XSDboolean);
        return value != null && value.getBoolean();
    }

    /**
     * PREFIX lines for a rule: the sh:declare of each sh:prefixes value and of
     * its owl:imports closure, or every sh:declare in the graph if the rule has
     * no sh:prefixes.
     */
    static String prefixes(Resource rule) {
        Model model = rule.getModel();
        List<RDFNode> declarations = new ArrayList<>();
        if (!rule.hasProperty(sh("prefixes"))) {
            declarations.addAll(model.listObjectsOfProperty(sh("declare")).toList());
        } else {
            Set<RDFNode> seen = new HashSet<>();
            Deque<RDFNode> todo = new ArrayDeque<>();
            rule.listProperties(sh("prefixes")).forEach(s -> todo.add(s.getObject()));
            while (!todo.isEmpty()) {
                RDFNode n = todo.pop();
                if (!n.isResource() || !seen.add(n)) continue;
                n.asResource().listProperties(sh("declare")).forEach(s -> declarations.add(s.getObject()));
                n.asResource().listProperties(OWL.imports).forEach(s -> todo.add(s.getObject()));
                todo.addAll(model.listSubjectsWithProperty(OWL2_VERSION_IRI, n).toList());
            }
        }
        Map<String, String> found = new TreeMap<>();
        for (RDFNode d : declarations) {
            Resource r = d.asResource();
            Literal prefix = single(r, "prefix", XSDDatatype.XSDstring);
            Literal namespace = single(r, "namespace", XSDDatatype.XSDanyURI, XSDDatatype.XSDstring);
            if (prefix == null || namespace == null) throw new Failure("incomplete sh:declare for " + rule);
            String iri = namespace.getLexicalForm();
            String old = found.put(prefix.getString(), iri);
            if (old != null && !old.equals(iri))
                throw new Failure("prefix " + prefix.getString() + ": is declared twice for " + rule);
        }
        return found.entrySet().stream()
            .map(e -> "PREFIX " + e.getKey() + ": <" + e.getValue() + ">\n").collect(Collectors.joining());
    }

    static final Property OWL2_VERSION_IRI = ResourceFactory.createProperty(OWL.getURI() + "versionIRI");

    // ---- Running the rules (spec section 8) --------------------------------

    static class Engine {
        final List<Rule> rules;
        final int maxIterations;
        final boolean log;
        final Graph evaluation;
        final DatasetGraph dataset;
        final Set<Triple> inferred = new HashSet<>();
        final Map<Resource, Set<Triple>> byRule = new LinkedHashMap<>();
        final Node now = NodeFactoryExtra.nowAsDateTime();

        /** Takes over the base graph, and adds the inferred triples to it. */
        Engine(List<Rule> rules, Graph base, int maxIterations, boolean log) {
            this.rules = rules;
            this.maxIterations = maxIterations;
            this.log = log;
            this.evaluation = base;
            dataset = new DatasetGraphMapLink(evaluation);
            // The base graph is a view, not a copy, so it costs nothing to
            // offer it to every rule, however the rule may refer to it.
            dataset.addGraph(NodeFactory.createURI(BASE_GRAPH), new GraphBase() {
                @Override protected ExtendedIterator<Triple> graphBaseFind(Triple pattern) {
                    return evaluation.find(pattern).filterDrop(inferred::contains);
                }
            });
        }

        Result run() {
            for (List<Rule> layer : grouped(rules, Rule::layer)) {
                iterate(layer.stream().filter(Rule::runOnce).toList());
                List<Rule> iterating = layer.stream().filter(r -> !r.runOnce()).toList();
                for (int i = 1; iterate(iterating) > 0; i++)
                    if (i >= maxIterations)
                        throw new Failure("still inferring after " + maxIterations + " iterations; does a rule need sh:runOnce?");
            }
            Set<Node> blanks = new HashSet<>();
            inferred.forEach(t -> Skolemizer.collectBlanks(t, blanks));
            Set<Node> wanted = reifiers(inferred);
            wanted.addAll(blanks);
            return new Result(byRule, blanks, inBase(wanted));
        }

        /** Those of the nodes that the base graph mentions, inside triple terms too. */
        Set<Node> inBase(Set<Node> wanted) {
            Set<Node> found = new HashSet<>();
            if (wanted.isEmpty()) return found;
            Iterator<Triple> base = dataset.getGraph(NodeFactory.createURI(BASE_GRAPH)).find();
            while (base.hasNext())
                forEachNode(base.next(), n -> { if (wanted.contains(n)) found.add(n); });
            return found;
        }

        /** Run each rule once, in sh:order, and return how many triples were new. */
        int iterate(List<Rule> layerRules) {
            int added = 0;
            for (List<Rule> group : grouped(layerRules, Rule::order)) {
                // Rules of the same order must not see each other's triples.
                List<Triple> pending = new ArrayList<>();
                for (Rule rule : group) pending.addAll(execute(rule));
                for (Triple t : pending)
                    if (inferred.add(t)) { evaluation.add(t); added++; }
            }
            return added;
        }

        List<Triple> execute(Rule rule) {
            long start = System.currentTimeMillis();
            List<Triple> found = new ArrayList<>();
            Set<Triple> mine = byRule.computeIfAbsent(rule.node(), n -> new HashSet<>());
            // Jena would otherwise match some properties, such as rdfs:member,
            // to more than the triples that have them.
            try (QueryExec exec = QueryExec.dataset(dataset).query(rule.query())
                     .set(ARQConstants.sysCurrentTime, now).set(ARQ.enablePropertyFunctions, false).build()) {
                for (Iterator<Triple> it = exec.constructTriples(); it.hasNext(); ) {
                    Triple t = it.next();
                    // Triples of the base graph are not inferred. The evaluation
                    // graph holds those and the ones inferred before this.
                    if (evaluation.contains(t) && !inferred.contains(t)) continue;
                    if (t.getPredicate().equals(TEMP_TRIPLE)) throw new Unsupported("sh:tempTriple, in " + rule.node());
                    if (mine.add(t)) found.add(t);
                }
            } catch (QueryException e) {
                throw new Failure(rule.node() + " failed: " + e.getMessage());
            }
            if (log) System.err.printf("  %-60s %8d triples %6d ms%n", shortName(rule.node()), found.size(), System.currentTimeMillis() - start);
            return found;
        }

        static List<List<Rule>> grouped(List<Rule> rules, java.util.function.Function<Rule, BigDecimal> key) {
            return List.copyOf(rules.stream()
                .collect(Collectors.groupingBy(key, TreeMap::new, Collectors.toList())).values());
        }
    }

    // ---- Writing the results -----------------------------------------------

    /**
     * The result with an IRI in place of each blank node, the same in every run.
     * This is done after the rules have run, so they see blank nodes as usual.
     * A blank node of the data files can't be renamed there too, so the output
     * would say things about a node that is nowhere else. That is refused.
     */
    static Result skolemize(Result result, String prefix) {
        Map<Triple, Set<String>> rules = new HashMap<>();
        result.byRule().forEach((rule, triples) -> {
            for (Triple t : triples) {
                Set<Node> blanks = new HashSet<>();
                Skolemizer.collectBlanks(t, blanks);
                if (blanks.isEmpty()) continue;
                if (blanks.stream().anyMatch(result.inBase()::contains))
                    throw new Unsupported("inferring a triple with a blank node of the data, which needs an IRI: " + nt(t) + ", in " + rule);
                // The IRIs depend on which rule inferred what.
                if (!rule.isURIResource()) throw new Failure("a rule that infers blank nodes needs an IRI: " + rule);
                rules.computeIfAbsent(t, k -> new TreeSet<>()).add(rule.getURI());
            }
        });
        if (rules.isEmpty()) return result;
        Map<Triple, String> facts = new HashMap<>();
        rules.forEach((t, iris) -> facts.put(t, String.join(" ", iris)));
        Map<Node, Node> iris = Skolemizer.iris(facts, prefix);
        Map<Resource, Set<Triple>> byRule = new LinkedHashMap<>();
        result.byRule().forEach((rule, triples) -> byRule.put(rule,
            triples.stream().map(t -> Skolemizer.replace(t, iris)).collect(Collectors.toSet())));
        return new Result(byRule, new HashSet<>(iris.values()), result.inBase());
    }

    static Set<Node> reifiers(Set<Triple> inferred) {
        return inferred.stream().filter(t -> t.getPredicate().equals(REIFIES))
            .map(Triple::getSubject).collect(Collectors.toSet());
    }

    static boolean mentions(Node term, Node n) {
        return term.equals(n) || term.isTripleTerm()
            && (mentions(term.getTriple().getSubject(), n) || mentions(term.getTriple().getObject(), n));
    }

    static void forEachNode(Triple t, Consumer<Node> action) {
        for (Node n : List.of(t.getSubject(), t.getObject()))
            if (n.isTripleTerm()) forEachNode(n.getTriple(), action); else action.accept(n);
    }

    /**
     * The triples a rule wrote about other triples, which go with the
     * provenance: rdf:reifies, whatever else is said of the reifier, and the
     * same for the blank nodes that only this leads to.
     */
    static Set<Triple> annotations(Result result) {
        Set<Triple> inferred = result.inferred();
        Set<Node> reifiers = reifiers(inferred);
        // A reifier that is also part of the data (a rule reusing a
        // contribution's IRI, say) would take that node's own triples with it.
        for (Node reifier : reifiers) if (result.inBase().contains(reifier)) throw reifierInData(reifier);
        for (Triple t : inferred)
            if (t.getPredicate().equals(REIFIES) && mentions(t.getObject(), t.getSubject())) throw reifierInData(t.getSubject());
        for (Set<Triple> triples : result.byRule().values()) {
            Set<Node> own = reifiers(triples);
            for (Triple t : triples)
                if (reifiers.contains(t.getSubject()) && !own.contains(t.getSubject())) throw reifierInData(t.getSubject());
        }

        // The reifiers, and the blank nodes that can be reached from them.
        Set<Node> annotating = new HashSet<>(reifiers);
        Map<Node, List<Node>> links = new HashMap<>();
        for (Triple t : inferred)
            if (result.blanks().contains(t.getObject())) links.computeIfAbsent(t.getSubject(), k -> new ArrayList<>()).add(t.getObject());
        Deque<Node> todo = new ArrayDeque<>(reifiers);
        while (!todo.isEmpty())
            for (Node n : links.getOrDefault(todo.pop(), List.of()))
                if (annotating.add(n)) todo.add(n);

        // Those that the data mentions too are data, and so is what they lead to.
        Set<Node> inData = new HashSet<>();
        do {
            inData.clear();
            for (Triple t : inferred) mentionedByData(t, annotating, inData);
            for (Node n : inData) if (reifiers.contains(n)) throw reifierInData(n);
        } while (annotating.removeAll(inData));

        for (Triple t : inferred)
            if (t.getPredicate().equals(REIFIES) && t.getObject().isTripleTerm()) {
                // Such a node may be the thing that the annotated triple is
                // about, and so data, or a part of another annotation.
                Node subject = t.getObject().getTriple().getSubject();
                if (annotating.contains(subject) && !reifiers.contains(subject))
                    throw new Failure("a blank node is both in an annotation and the subject of an annotated triple; give it an IRI: " + nt(t));
            }
        return inferred.stream().filter(t -> annotating.contains(t.getSubject())).collect(Collectors.toSet());
    }

    /** Collect the nodes in a triple's object. An annotation is not data, but the triple that it reifies may be. */
    static void mentionedByData(Triple t, Set<Node> annotating, Set<Node> into) {
        Node object = t.getObject();
        if (annotating.contains(t.getSubject())) {
            if (object.isTripleTerm()) mentionedByData(object.getTriple(), annotating, into);
        } else if (object.isTripleTerm()) forEachNode(object.getTriple(), into::add);
        else into.add(object);
    }

    static Failure reifierInData(Node reifier) {
        return new Failure("a reifier is also a node of the data: " + reifier);
    }

    static String nt(Triple t) {
        return NodeFmtLib.strNT(t.getSubject()) + " " + NodeFmtLib.strNT(t.getPredicate()) + " " + NodeFmtLib.strNT(t.getObject());
    }

    /** One line per triple, sorted, so that two builds can be compared with diff. */
    static List<String> dataLines(Set<Triple> triples) {
        return triples.stream().map(t -> nt(t) + " .").sorted().toList();
    }

    static List<String> provenanceLines(Result result) {
        Set<Triple> annotations = annotations(result);
        List<String> lines = new ArrayList<>(dataLines(annotations));
        for (var entry : result.byRule().entrySet()) {
            Resource rule = entry.getKey();
            if (!rule.isURIResource()) throw new Failure("a rule needs an IRI for its provenance to be recorded: " + rule);
            for (Triple t : entry.getValue()) {
                if (annotations.contains(t)) continue;
                String triple = nt(t);
                String reifier = "<" + DERIVATION + Skolemizer.hash(triple + " " + rule.getURI()) + ">";
                lines.add(reifier + " <" + REIFIES.getURI() + "> <<( " + triple + " )>> .");
                lines.add(reifier + " <" + SOURCE_RULE.getURI() + "> <" + rule.getURI() + "> .");
            }
        }
        Collections.sort(lines);
        return lines;
    }

    static String shortName(Resource node) {
        if (!node.isURIResource()) return node.toString();
        String uri = node.getURI();
        return uri.substring(Math.max(uri.lastIndexOf('/'), uri.lastIndexOf('#')) + 1);
    }

    record Output(Path path, List<String> lines) {}

    /** Write every file, or none: a failure must not leave half a build behind. */
    static void writeAll(List<Output> files) throws IOException {
        // A temporary file is otherwise private to its owner. The umask still
        // applies to these permissions, as it does to any new file.
        var permissions = PosixFilePermissions.asFileAttribute(PosixFilePermissions.fromString("rw-rw-rw-"));
        Map<Path, Path> temporary = new LinkedHashMap<>();
        Set<Path> targets = new HashSet<>();
        try {
            for (Output file : files) {
                Path dir = file.path().toAbsolutePath().getParent();
                Files.createDirectories(dir);
                // The real path, so that two spellings of one file are the same.
                Path target = dir.toRealPath().resolve(file.path().getFileName());
                if (!targets.add(target)) throw new Failure("two outputs would be written to " + target);
                Path tmp = Files.createTempFile(target.getParent(), "." + target.getFileName(), ".tmp", permissions);
                temporary.put(tmp, target);
                try (BufferedWriter w = Files.newBufferedWriter(tmp)) {
                    for (String line : file.lines()) { w.write(line); w.write('\n'); }
                }
            }
            for (var e : temporary.entrySet()) Files.move(e.getKey(), e.getValue(), StandardCopyOption.REPLACE_EXISTING);
        } finally {
            for (Path tmp : temporary.keySet()) Files.deleteIfExists(tmp);
        }
    }

    // ---- Command line ------------------------------------------------------

    static final String USAGE = """
        usage: rules --rules FILE... --data FILE... [--rule-set IRI...]
                     (--out FILE | --out-dir DIR) [--provenance FILE] [--base IRI]
                     [--skolem-prefix IRI] [--max-iterations N]

        --rules, --data and --rule-set may be repeated.
        --rule-set     run only these rule sets, together; default: every rule
        --out          write all the inferred triples to one file
        --out-dir      write DIR/<name>.ttl for each --rule-set, named after its IRI
        --provenance   write each triple's sh:sourceRule, and any annotations the
                       rules make themselves, here instead of with the data
        --base         resolve relative IRIs in the rules, their queries and the data
                       against this; default: %s
        --skolem-prefix
                       start of the IRIs that replace inferred blank nodes;
                       default: %s
        """.formatted(DEFAULT_BASE, DEFAULT_SKOLEM_PREFIX);

    public static void main(String[] args) {
        LogCtl.setLogging();
        try {
            run(args);
        } catch (Failure | IOException | org.apache.jena.shared.JenaException e) {
            System.err.println("rules: " + e.getMessage());
            System.exit(e instanceof Unsupported ? 3 : 1);
        } catch (IllegalArgumentException e) {
            System.err.println("rules: " + e.getMessage() + "\n\n" + USAGE);
            System.exit(2);
        }
    }

    static void run(String[] args) throws IOException {
        Map<String, List<String>> options = new HashMap<>();
        Set<String> names = Set.of("--rules", "--data", "--rule-set", "--out", "--out-dir", "--provenance",
            "--base", "--skolem-prefix", "--max-iterations");
        for (int i = 0; i < args.length; i += 2) {
            if (!names.contains(args[i])) throw new IllegalArgumentException("unknown option " + args[i]);
            if (i + 1 == args.length) throw new IllegalArgumentException(args[i] + " needs a value");
            options.computeIfAbsent(args[i], k -> new ArrayList<>()).add(args[i + 1]);
        }
        for (String once : List.of("--out", "--out-dir", "--provenance", "--base", "--skolem-prefix", "--max-iterations"))
            if (options.getOrDefault(once, List.of()).size() > 1) throw new IllegalArgumentException(once + " given twice");
        if (!options.containsKey("--rules")) throw new IllegalArgumentException("--rules is required");
        if (!options.containsKey("--data")) throw new IllegalArgumentException("--data is required");
        if (options.containsKey("--out") == options.containsKey("--out-dir"))
            throw new IllegalArgumentException("give either --out or --out-dir");
        if (options.containsKey("--out-dir") && !options.containsKey("--rule-set"))
            throw new IllegalArgumentException("--out-dir needs at least one --rule-set");
        int maxIterations = Integer.parseInt(options.getOrDefault("--max-iterations", List.of("1000")).get(0));
        String baseIri = absoluteIri(options, "--base", DEFAULT_BASE);
        String skolemPrefix = absoluteIri(options, "--skolem-prefix", DEFAULT_SKOLEM_PREFIX);

        Model model = ModelFactory.createDefaultModel();
        for (String f : options.get("--rules")) RDFDataMgr.read(model, f, baseIri, null);
        List<Resource> ruleSets = options.getOrDefault("--rule-set", List.of()).stream().map(model::createResource).toList();
        List<Rule> rules = readRules(model, ruleSets, baseIri);
        if (rules.isEmpty()) throw new Failure("no rules to run");

        long start = System.currentTimeMillis();
        Graph base = GraphMemFactory.createDefaultGraphSameTerm();
        for (String f : options.get("--data")) RDFDataMgr.read(base, f, baseIri, null);
        System.err.printf("rules: loaded %d triples in %d ms%n", base.size(), System.currentTimeMillis() - start);

        Result result = skolemize(new Engine(rules, base, maxIterations, true).run(), skolemPrefix);
        // Legitimate, but also what a mistyped pattern looks like.
        result.byRule().forEach((rule, triples) -> {
            if (triples.isEmpty()) System.err.println("rules: warning: " + rule + " inferred nothing");
        });

        boolean provenance = options.containsKey("--provenance");
        List<Output> files = new ArrayList<>();
        if (options.containsKey("--out")) {
            files.add(new Output(Path.of(options.get("--out").get(0)), outputLines(result, result.byRule().keySet(), provenance)));
        } else {
            for (Resource set : ruleSets) {
                Path file = Path.of(options.get("--out-dir").get(0), shortName(set) + ".ttl");
                files.add(new Output(file, outputLines(result, members(model, set), provenance)));
            }
        }
        if (provenance) files.add(new Output(Path.of(options.get("--provenance").get(0)), provenanceLines(result)));
        writeAll(files);
        System.err.printf("rules: inferred %d triples, %d ms in all%n", result.inferred().size(), System.currentTimeMillis() - start);
    }

    static String absoluteIri(Map<String, List<String>> options, String name, String otherwise) {
        String iri = options.getOrDefault(name, List.of(otherwise)).get(0);
        try {
            if (IRIx.create(iri).isAbsolute()) return iri;
        } catch (IRIException e) { /* reported below */ }
        throw new IllegalArgumentException(name + " is not an absolute IRI: " + iri);
    }

    static List<String> outputLines(Result result, Set<Resource> rules, boolean withoutAnnotations) {
        Set<Triple> triples = new HashSet<>();
        for (Resource r : rules) triples.addAll(result.byRule().getOrDefault(r, Set.of()));
        if (withoutAnnotations) triples.removeAll(annotations(result));
        return dataLines(triples);
    }
}
