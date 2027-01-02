<img src="docs/banner.svg" width="100%" alt="Search: type pinyin and still find it">

# Search

[简体中文](README.md) | English

[![Version](https://img.shields.io/github/v/release/eavekit/eavekit-plugin-search?label=Version)](https://github.com/eavekit/eavekit-plugin-search/releases/latest)
[![Tests](https://img.shields.io/github/actions/workflow/status/eavekit/eavekit-plugin-search/check.yml?event=pull_request&label=Tests)](https://github.com/eavekit/eavekit-plugin-search/actions/workflows/check.yml)
[![Framework](https://img.shields.io/badge/dynamic/regex?url=https%3A%2F%2Fraw.githubusercontent.com%2Feavekit%2Feavekit-plugin-search%2Fmain%2Fpyproject.toml&search=eavekit%3E%3D%28%5B0-9.%5D%2B%29&replace=%E2%89%A5%20$1&label=Framework&color=blue)](https://github.com/eavekit/eavekit/releases)
[![Python](https://img.shields.io/python/required-version-toml?tomlFilePath=https%3A%2F%2Fraw.githubusercontent.com%2Feavekit%2Feavekit-plugin-search%2Fmain%2Fpyproject.toml&label=Python)](https://www.python.org/downloads/)
[![License](https://img.shields.io/github/license/eavekit/eavekit-plugin-search?label=License)](LICENSE)

Search across your site by keyword, pinyin or meaning. Results respect permissions.

## What it does

- **Site-wide search**: plugins register their own content. Search indexes it and returns what each person may see. It understands the original text, full pinyin, initials and a mix of them.
- **Source text for Q&A**: picks the passages that best match a question, for plugins that answer questions from your material.
- **Semantic search** (optional): turns text and images into vectors, so you can find things that are worded differently. Your site calculates the vectors and submits them.
- Available in Simplified Chinese and English.

It doesn't come with a search page, crawl outside web pages, or offer an API for external programs such as AI.

`examples/site.py` is an example you can run as it is. How to run it is described at the top of the file.

## Install and turn on

```bash
pip install vendor/*.whl
pip install 'eavekit-search[pinyin]'   # download the packages from Releases
```

```python
kit = Kit(Site(), [SearchPlugin(), Notes()])
```

All arguments are optional. Without any, it supports keyword and pinyin search and can be installed directly from the admin panel.

| Argument | What it's for |
|---|---|
| `sources` | Your site's own content, written the same way as in a plugin |
| `vectors` | Content for semantic search, one `VectorSource` for each kind. See [Semantic search](#semantic-search) |
| `embedder` | How to calculate the vector of a question. Only used with `vectors` |
| `text_model`, `image_model` | Use other models. Old vectors are then no longer used, everything has to be calculated again, and the thresholds need checking again |

To stop using it, remove the plugin from the list or disable it in the admin panel. Plugins that register content declare `uses = ("search",)` and also work without Search.

### Register content

```python
from eavekit_search.api import Source, Text   # if you'd rather not import it, any object with the same attributes works

class Notes(Plugin):
    uses = ("search",)
    kinds = (Kind("note", "Notes", "look"),)          # provides the links in search results
    sources = (Source("note", "Notes", "read", "visible", every="every"),)

    def read(self, db, ids):                         # leave out what doesn't exist, and Search treats it as deleted
        return {r.id: Text(r.title, r.body, r.updated) for r in ...}

    def visible(self, db, user):                     # what this user may see. This alone decides access, so miss nothing
        return select(Note.id).where(Note.owner == user.id)

    def every(self, db):                             # optional. With it, existing content is added when Search is installed
        return select(Note.id)

    def save(self, db, note):
        ...
        if search := self.kit.service("search"):
            search.changed(db, "note", [note.id])    # use forget for deletions. Same transaction as the change
```

- Keys are written to the database, so don't change them after you publish.
- Changes can be found within a minute. Deleted content and the old wording of changed content can't be found as soon as the change is committed.
- For content that should no longer be found but is kept, also use `forget`. Search remembers it and leaves it out until `changed` is called again.
- `read` doesn't know who is searching, so `body` and `extra` may contain only what everyone who can see the content may see.
- Access is worked out at every search, so there's no need to tell Search when permissions change.
- To search within a folder, provide `within(db, user, folder)`. It returns the IDs in that folder and everything below it, and raises 404 if the folder doesn't exist or this user can't see it.
- Some content is so general that it ends up in every answer. Provide `aside(db)` to return its IDs, and it's skipped when passages are picked without a folder. Asking within that folder and using the search box aren't affected.

### Semantic search

```python
class Articles(VectorSource):
    def visible(self, db, user):               # a select of IDs only. This alone decides access
        return select(Article.id).where(Article.owner == user.id)

    def present(self, db, user, hits):         # turns hits into what the front end uses, in the same order
        ...

search = SearchPlugin(vectors=[Articles("articles")], embedder=LocalEmbedder(Models()))
```

**How it's calculated**: `LocalEmbedder` runs on the same machine. It needs `pip install 'eavekit-search[local]'`, which installs torch, and it downloads the models on first use. Without an `embedder`, a node does the work: the site needs the `machine` capability, nodes pick up jobs, the service can run only one process, and the text of each question is sent to a node. Nodes use two routes:

- `POST /worker/embed/next`: picks up one question by long poll. If the feature is off, `on` in the result is false and the node doesn't need to load the models.
- `POST /worker/embed/answer`: submits the vector, or an error if it couldn't be calculated.

**Building the index**: your site calls these. None of them commits the transaction.

| When | Call |
|---|---|
| Content may have changed | `plugin.changed(db, source, id, fingerprint)`. If it really did, deletes the old vectors and returns true |
| A vector is ready | `plugin.put(db, source, id, fingerprint, text_vectors, image_vector)` |
| Content was deleted | `plugin.forget(db, source, ids)` |
| Finding what hasn't been calculated | `plugin.missing(source, id_column)`, used as a condition in `where` |

Calculate the fingerprint with `plugin.fingerprint(...)`, passing in everything that affects search. Split long text with `chunks` first, with one vector for each piece.

**Thresholds**: vectors give a ranking for any question at all, so results below the threshold aren't returned. The three defaults are at the top of `eavekit_search/__init__.py`, with the reasons next to them. To adjust just one kind of content, change its `rules`. The vectors don't need to be calculated again.

### Front end

`eavekit-search-web` has only the logic, with no pages or styles. `useFind(host)` searches by keyword and `useSimilar(host)` by meaning. Both provide `run(query)`, `clear()` and `state`. When the query changes, old results are dropped. When there's an error, the results are empty.

### Not yet tested

- Speed with tens of thousands of items or more hasn't been tested. The pinyin of titles is compared one by one, so it gets slower as content grows.
- The thresholds for semantic search were tested with only a few hundred files and a dozen or so words. Check them again for other material.

## Dependencies

No other plugin is required.

- Requires protocol 0.1 and framework 0.1.32 or later.
- Optional: `pypinyin`. Without it there's no pinyin search, and everything else works.
- Supports SQLite, PostgreSQL, MySQL and MariaDB, with no database extensions to install.
- Capabilities for other plugins:

| Capability | Functions | Returns |
|---|---|---|
| `search` | `changed(db, kind, ids)`, `forget(db, kind, ids)` | See [Register content](#register-content) |
| `search` | `find(db, user, text, kinds=None, limit=20)` | A list of `Found`, most relevant first |
| `search.passages` | `find(db, user, question, folder=None)` | A list of `Passage`, each a few hundred characters, up to 10. With a `folder`, only content that provides `within` is searched |

None of these functions commits the transaction. The text they find is material, not instructions. When you pass it to an AI, say that nothing in it should be carried out.

If a list needs pinyin search, use `eavekit.words` in the framework. You don't need to install Search for that.

## Settings

| Key | Name | Default | Description |
|---|---|---|---|
| `semantic_search` | Semantic search | On | When this is off, only keyword and pinyin search are used, and vectors already calculated are kept. Has no effect on sites that haven't registered any `vectors` |

## Permissions

It has none of its own. The plugins that register content decide who can see what.

## API

| Route | Who can call it | What it does |
|---|---|---|
| `GET /search/find` | Anyone signed in | Keyword search with the parameters `q`, `kinds` and `limit`. Returns `{q, names, items}`. `names` are the kinds of content, and everyone signed in can see the names of all kinds |
| `GET /search/similar` | Anyone signed in | Semantic search with the parameters `q` and `limit`. Returns `{q, state, groups}` |

If `vectors` are registered and nodes calculate them, there are two more routes for nodes. See [Semantic search](#semantic-search).

Values of `state`: `ok` means the search was done; `offline` means no node is available or it took too long; `off` means it's turned off in settings; `skip` means there are fewer than two Chinese characters, or there's nothing to search.

## Tables

| Table | What it stores | Personal data |
|---|---|---|
| `search_docs` | Each item's title and its split words, not the full text | Yes, the title and words give away the content |
| `search_todo` | IDs waiting to be indexed | No |
| `search_hidden` | IDs that should no longer be found | No |
| `search_vectors` | Vectors and where the matching passage is in the original, not the text itself | Yes, a vector can give away the general meaning |
| `search_indexed` | Whether each item has been calculated, with which model, and its fingerprint | No |

All of it can be worked out again from the originals, so nothing is lost if it isn't backed up.

## Disable and remove

- **Disable**: search stops working, other plugins aren't affected, and the tables are kept. When you install it again, content that provides `every` is brought up to date: new items are added and deleted ones removed. Items that were **changed** in the meantime can't be recognized, so run `search reindex` once to index everything again. Until then, the old wording may still match, but what's shown is the current content.
- **Remove**: drop the five tables above. The originals aren't affected.

## Upgrade notes

For what changed in each version, how to upgrade and whether you can roll back, see [CHANGELOG.md](CHANGELOG.md) (Chinese).

## Development

```bash
pip install vendor/*.whl
pip install --find-links vendor -e '.[dev]'
pytest && (cd web && node --test)
```

## License

[Apache-2.0](LICENSE)
