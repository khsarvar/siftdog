from siftdog.rank import best_chunks, bm25_scores, chunk, combine_scores, rerank


def test_bm25_prefers_matching_doc():
    scores = bm25_scores("python install", ["the weather is nice", "install python today"])
    assert scores[1] > scores[0] == 0.0


def test_chunk_packs_paragraphs_and_wraps_long_ones():
    text = "short one\n\nshort two\n\n" + "word " * 300
    chunks = chunk(text, max_chars=100)
    assert chunks[0] == "short one\n\nshort two"
    assert all(len(c) <= 100 for c in chunks)


def test_best_chunks_returns_document_order():
    text = "\n\n".join(["alpha " * 120, "install python " * 40, "beta " * 120])
    chunks, top = best_chunks("install python", text, n=1)
    assert len(chunks) == 1 and "install" in chunks[0] and top > 0


def test_combine_scores_bounded_and_rank_prior():
    scores = combine_scores([0.0, 0.0, 0.0])
    assert scores == sorted(scores, reverse=True)
    assert all(0 <= s <= 1 for s in combine_scores([5.0, 1.0, 0.0]))


def order(query, *urls, text="same words"):
    return [urls[i] for i in rerank(query, [(u, text) for u in urls])]


def test_rerank_lifts_documentation_on_the_site_named_in_the_query():
    tutorials = [f"https://tutorial{i}.example/postgresql" for i in range(20)]
    official = "https://www.postgresql.org/docs/current/sql-createindex.html"
    assert order("postgresql create index", *tutorials, official)[0] == official
    joined = "https://nextjs.org/docs/app"  # "next.js" is two words to the tokenizer
    assert order("next.js routing", *tutorials, joined)[0] == joined


def test_rerank_ignores_a_site_that_only_contains_the_name():
    first, partial = "https://a.example/x", "https://fastapitutorial.com/x"
    assert order("fastapi dependency", first, partial) == [first, partial]


def test_rerank_gives_forums_old_versions_and_translations_no_boost():
    first = "https://a.example/x"
    for host in ("discuss.kotlinlang.org", "v2.vite.dev", "de.vuejs.org"):
        name = host.split(".")[1]
        assert order(name, first, f"https://{host}/docs/x")[0] == first
    # A two-letter site isn't a translation of one.
    assert (
        order("go context", first, "https://go.dev/doc/context")[0] == "https://go.dev/doc/context"
    )


def test_rerank_puts_two_pages_per_site_first_and_drops_none():
    urls = [f"https://docs.one.example/{i}" for i in range(4)] + ["https://two.example/x"]
    got = order("query", *urls)
    assert got[2] == "https://two.example/x" and sorted(got) == sorted(urls)
    uk = [f"https://s{i}.co.uk/x" for i in range(4)]  # four sites, not four pages of co.uk
    assert order("query", *uk) == uk


def test_rerank_copes_with_no_pages_and_unparseable_urls():
    assert rerank("query", []) == []
    assert sorted(rerank("a the", [("http://[bad", ""), ("", ""), ("https://x.example", "")])) == [
        0,
        1,
        2,
    ]
