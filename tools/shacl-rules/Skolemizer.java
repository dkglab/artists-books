import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.*;
import java.util.stream.Collectors;

import org.apache.jena.graph.*;

/**
 * Names blank nodes by what is said about them, so that the same triples always
 * get the same IRIs, whatever labels the blank nodes had in this run.
 *
 * Each node gets a hash of the facts it is in, then of those and its neighbours'
 * hashes, and so on until no more nodes can be told apart. Nodes that still look
 * alike are either interchangeable, so that it doesn't matter which gets which
 * name, or are told apart by trying each in turn and keeping the first result in
 * sort order. RDFC-1.0 works in much the same way, but has no triple terms.
 */
class Skolemizer {

    /** A triple and the rules that inferred it. Which rule it was is part of
     *  the output, so nodes that differ only in that are not alike. */
    record Fact(Triple triple, String rules, Set<Node> blanks) {}

    /** Only highly symmetrical data, such as a dozen nodes all linked to each other, needs many. */
    static final int MAX_TRIES = 10_000;

    private int tries;

    /** An IRI for each blank node in the triples, which are given with their rules. */
    static Map<Node, Node> iris(Map<Triple, String> triples, String prefix) {
        List<Fact> facts = new ArrayList<>();
        Set<Node> blanks = new LinkedHashSet<>();
        triples.forEach((t, rules) -> {
            Set<Node> found = new LinkedHashSet<>();
            collectBlanks(t, found);
            if (!found.isEmpty()) { facts.add(new Fact(t, rules, found)); blanks.addAll(found); }
        });
        Map<Node, Node> iris = new HashMap<>();
        new Skolemizer().nameAll(blanks, facts, Map.of(), true)
            .forEach((node, name) -> iris.put(node, NodeFactory.createURI(prefix + name)));
        return iris;
    }

    static void collectBlanks(Triple t, Set<Node> into) {
        for (Node n : List.of(t.getSubject(), t.getPredicate(), t.getObject())) {
            if (n.isBlank()) into.add(n);
            else if (n.isTripleTerm()) collectBlanks(n.getTriple(), into);
        }
    }

    /** The triple with nodes replaced, inside triple terms too. */
    static Triple replace(Triple t, Map<Node, Node> by) {
        return Triple.create(replace(t.getSubject(), by), replace(t.getPredicate(), by), replace(t.getObject(), by));
    }

    static Node replace(Node n, Map<Node, Node> by) {
        if (n.isTripleTerm()) return NodeFactory.createTripleTerm(replace(n.getTriple(), by));
        return by.getOrDefault(n, n);
    }

    // ---- Naming ------------------------------------------------------------

    /** Name the nodes, given the names of any others in the facts. */
    private Map<Node, String> nameAll(Set<Node> nodes, List<Fact> facts, Map<Node, String> known, boolean top) {
        Map<Node, String> names = new HashMap<>();
        // Groups of nodes with no unnamed node in common can't affect each other.
        // Those that come out the same are interchangeable, and just numbered.
        Map<String, Integer> seen = new HashMap<>();
        for (List<Fact> group : connected(nodes, facts)) {
            if (top) tries = 0;
            Set<Node> members = group.stream().flatMap(f -> f.blanks().stream()).filter(nodes::contains)
                .collect(Collectors.toCollection(LinkedHashSet::new));
            Map<Node, String> local = nameGroup(members, group, known);
            String form = hash(form(group, known, local));
            int number = seen.merge(form, 1, Integer::sum);
            local.forEach((node, name) -> names.put(node, hash(form + " " + number + " " + name)));
        }
        return names;
    }

    private Map<Node, String> nameGroup(Set<Node> nodes, List<Fact> facts, Map<Node, String> known) {
        Map<String, List<Node>> alike = new TreeMap<>();
        refine(nodes, facts, known).forEach((node, h) -> alike.computeIfAbsent(h, k -> new ArrayList<>()).add(node));

        Map<Node, String> unique = new HashMap<>();
        alike.forEach((h, same) -> { if (same.size() == 1) unique.put(same.get(0), h); });
        if (!unique.isEmpty()) return withRest(nodes, facts, known, unique);

        // Every node has a double. Single one out, which tells the rest apart
        // by where they are from it, and see which choice sorts first.
        var smallest = alike.entrySet().stream().min(Comparator.comparingInt(e -> e.getValue().size())).get();
        Map<Node, String> best = null;
        String bestForm = null;
        for (Node node : smallest.getValue()) {
            if (++tries > MAX_TRIES)
                throw new Rules.Failure("too many inferred blank nodes are alike to name them reproducibly; give them IRIs");
            Map<Node, String> names = withRest(nodes, facts, known, Map.of(node, hash("chosen " + smallest.getKey())));
            String form = form(facts, known, names);
            if (best == null || form.compareTo(bestForm) < 0) { best = names; bestForm = form; }
        }
        return best;
    }

    /** The names given, and names for the remaining nodes that build on them. */
    private Map<Node, String> withRest(Set<Node> nodes, List<Fact> facts, Map<Node, String> known, Map<Node, String> named) {
        Set<Node> rest = new LinkedHashSet<>(nodes);
        rest.removeAll(named.keySet());
        Map<Node, String> names = new HashMap<>(named);
        if (rest.isEmpty()) return names;
        Map<Node, String> nowKnown = new HashMap<>(known);
        nowKnown.putAll(named);
        names.putAll(nameAll(rest, facts, nowKnown, false));
        return names;
    }

    /** Hash each node's surroundings, further out each time, until that tells no more nodes apart. */
    private static Map<Node, String> refine(Set<Node> nodes, List<Fact> facts, Map<Node, String> known) {
        Map<Node, List<Fact>> about = new HashMap<>();
        for (Fact f : facts)
            for (Node b : f.blanks())
                if (nodes.contains(b)) about.computeIfAbsent(b, k -> new ArrayList<>()).add(f);
        Map<Node, String> hashes = new HashMap<>();
        for (Node n : nodes) hashes.put(n, "");
        for (int distinct = 1; ; ) {
            Map<Node, String> next = new HashMap<>();
            for (Node n : nodes) {
                Map<Node, String> self = Map.of(n, "self");
                next.put(n, hash(hashes.get(n) + "\n" + about.get(n).stream()
                    .map(f -> line(f, self, hashes, known)).sorted().collect(Collectors.joining("\n"))));
            }
            hashes.putAll(next);
            int now = new HashSet<>(next.values()).size();
            if (now == distinct || now == nodes.size()) return hashes;
            distinct = now;
        }
    }

    /** The facts about the nodes, in groups that share none of them. */
    private static Collection<List<Fact>> connected(Set<Node> nodes, List<Fact> facts) {
        Map<Node, Node> parent = new HashMap<>();
        for (Node n : nodes) parent.put(n, n);
        for (Fact f : facts) {
            Node first = null;
            for (Node b : f.blanks()) {
                if (!nodes.contains(b)) continue;
                if (first == null) first = root(parent, b);
                else parent.put(root(parent, b), first);
            }
        }
        Map<Node, List<Fact>> groups = new LinkedHashMap<>();
        for (Fact f : facts)
            f.blanks().stream().filter(nodes::contains).findFirst()
                .ifPresent(b -> groups.computeIfAbsent(root(parent, b), k -> new ArrayList<>()).add(f));
        return groups.values();
    }

    private static Node root(Map<Node, Node> parent, Node n) {
        while (parent.get(n) != n) {
            parent.put(n, parent.get(parent.get(n)));
            n = parent.get(n);
        }
        return n;
    }

    // ---- Text and hashes ---------------------------------------------------

    @SafeVarargs
    private static String form(List<Fact> facts, Map<Node, String>... names) {
        return facts.stream().map(f -> line(f, names)).sorted().collect(Collectors.joining("\n"));
    }

    /** The fact as text, with each blank node's name from the first map that has one. */
    @SafeVarargs
    private static String line(Fact f, Map<Node, String>... names) {
        Map<Node, Node> by = new HashMap<>();
        for (Node b : f.blanks())
            for (Map<Node, String> m : names)
                if (m.containsKey(b)) { by.put(b, NodeFactory.createURI("_:" + m.get(b))); break; }
        return Rules.nt(replace(f.triple(), by)) + " " + f.rules();
    }

    static String hash(String text) {
        try {
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(text.getBytes(StandardCharsets.UTF_8)));
        } catch (NoSuchAlgorithmException e) { throw new IllegalStateException(e); }
    }
}
