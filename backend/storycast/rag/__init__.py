"""RAG layer: chunking, embeddings, hybrid retrieval, rerank.

Package layout (owner: dialogue/RAG teammate):

* ``embed.py``   DashScope text-embedding -> custom OpenAI-compatible -> deterministic
                 hash fallback; always returns fixed-dim vectors
* ``chunker.py`` builds character-bible / plot-history / line-example chunks
* ``store.py``   hybrid (BM25 + cosine) retrieval over the ``chunks`` table
* ``rerank.py``  optional cross-encoder HTTP rerank with lexical fallback
"""
