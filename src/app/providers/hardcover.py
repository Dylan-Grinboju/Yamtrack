import logging

import requests
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from app import helpers
from app.models import MediaTypes, Sources
from app.providers import services

logger = logging.getLogger(__name__)

base_url = "https://api.hardcover.app/v1/graphql"
MAX_SEARCH_QUERY_LENGTH = 50


def cap_search_query(query):
    """Limit long book queries before sending them to Hardcover search."""
    query = str(query or "")

    if len(query) <= MAX_SEARCH_QUERY_LENGTH:
        return query

    capped_query = query[:MAX_SEARCH_QUERY_LENGTH]
    if query[MAX_SEARCH_QUERY_LENGTH].isspace():
        return capped_query.rstrip()

    word_boundary = capped_query.rfind(" ")
    if word_boundary == -1:
        return capped_query

    return capped_query[:word_boundary].rstrip()


def handle_error(error):
    """Handle Hardcover API errors."""
    error_resp = error.response
    status_code = error_resp.status_code

    try:
        error_json = error_resp.json()
    except requests.exceptions.JSONDecodeError as json_error:
        logger.exception("Failed to decode JSON response")
        raise services.ProviderAPIError(Sources.HARDCOVER.value, error) from json_error

    if status_code == requests.codes.unauthorized:
        details = error_json["error"]
        raise services.ProviderAPIError(Sources.HARDCOVER.value, error, details)

    raise services.ProviderAPIError(Sources.HARDCOVER.value, error)


def search(query, page):
    """Search for books on Hardcover."""
    query = cap_search_query(query)
    cache_key = (
        f"search_v2_{Sources.HARDCOVER.value}_{MediaTypes.BOOK.value}_{query}_{page}"
    )
    data = cache.get(cache_key)

    if data is None:
        search_query = """
        query SearchBooks($query: String!, $per_page: Int!, $page: Int!) {
          search(
            query: $query,
            query_type: "Book",
            per_page: $per_page,
            page: $page,
          ) {
            results
          }
        }
        """

        variables = {
            "query": query,
            "per_page": settings.PER_PAGE,
            "page": page,
        }

        try:
            response = services.api_request(
                Sources.HARDCOVER.value,
                "POST",
                base_url,
                params={"query": search_query, "variables": variables},
                headers={"Authorization": settings.HARDCOVER_API},
            )
        except requests.exceptions.HTTPError as error:
            response = handle_error(error)
        except requests.RequestException as error:
            raise services.ProviderAPIError(Sources.HARDCOVER, error) from error

        hits = response["data"]["search"]["results"]["hits"]
        results = [
            {
                "media_id": hit["document"]["id"],
                "source": Sources.HARDCOVER.value,
                "media_type": MediaTypes.BOOK.value,
                "title": hit["document"]["title"],
                "author": ", ".join((hit["document"].get("author_names") or [])[:2]),
                "year": hit["document"].get("release_year"),
                "image": get_image_url(hit["document"]),
            }
            for hit in hits
        ]
        total_results = response["data"]["search"]["results"]["found"]

        data = helpers.format_search_response(
            page,
            settings.PER_PAGE,
            total_results,
            results,
        )

        cache.set(cache_key, data)

    return data


def _graphql(query, **variables):
    """Fail on partial GraphQL results so a refresh retains the last good data."""
    try:
        response = services.api_request(
            Sources.HARDCOVER.value,
            "POST",
            base_url,
            params={"query": query, "variables": variables},
            headers={"Authorization": settings.HARDCOVER_API},
        )
    except requests.HTTPError as error:
        handle_error(error)
    except requests.RequestException as error:
        raise services.ProviderAPIError(Sources.HARDCOVER, error) from error
    if response.get("errors") or not response.get("data"):
        raise services.ProviderAPIError(Sources.HARDCOVER, response.get("errors"))
    return response["data"]


def _authors(book_data):
    """Keep author credits distinct from narrators, editors and translators."""
    authors = {}
    for credit in book_data.get("contributions") or []:
        author = credit.get("author")
        if (
            author
            and author.get("name")
            and (credit.get("contribution") or "Author").lower() == "author"
        ):
            authors[author["id"]] = author
    return list(authors.values())


def _series(book_data):
    """Preserve fractional positions for novellas and companion books."""
    return [
        {**row["series"], "position": row.get("position")}
        for row in book_data.get("book_series") or []
        if row.get("series") and row["series"].get("name")
    ]


def book(media_id):
    """Get metadata for a book from Hardcover."""
    cache_key = f"{Sources.HARDCOVER.value}_{MediaTypes.BOOK.value}_{media_id}"
    data = cache.get(cache_key)

    if data is None or "authors" not in data:
        book_query = """
        query GetBookDetails($book_id: Int!) {
          books_by_pk(id: $book_id) {
            id
            title
            cached_image(path: "url")
            description
            cached_tags(path: "Genre")
            rating
            ratings_count
            pages
            release_date
            slug
            contributions { contribution author { id name } }
            book_series { position series { id name } }
            default_cover_edition {
              edition_format
              isbn_13
              isbn_10
              release_date
              publisher {
                name
              }
            }
          }
        }
        """

        book_data = _graphql(book_query, book_id=int(media_id))["books_by_pk"]

        if not book_data:
            services.raise_not_found_error(
                Sources.HARDCOVER.value,
                media_id,
                "book",
            )

        edition_details = get_edition_details(book_data.get("default_cover_edition"))
        authors = _authors(book_data)
        names = [author["name"] for author in authors]

        data = {
            "media_id": book_data["id"],
            "source": Sources.HARDCOVER.value,
            "source_url": f"https://hardcover.app/books/{book_data['slug']}",
            "media_type": MediaTypes.BOOK.value,
            "title": book_data["title"],
            "authors": authors,
            "series": _series(book_data),
            "max_progress": book_data.get("pages"),
            "image": book_data.get("cached_image") or settings.IMG_NONE,
            "synopsis": book_data.get("description") or "No synopsis available.",
            "genres": get_tags(book_data.get("cached_tags")),
            "score": get_ratings(book_data.get("rating")),
            "score_count": book_data.get("ratings_count", 0),
            "details": {
                "format": edition_details.get("format"),
                "number_of_pages": book_data.get("pages"),
                "publish_date": edition_details.get("release_date")
                or book_data.get("release_date"),
                "author": names[0] if len(names) == 1 else names or None,
                "publisher": edition_details.get("publisher"),
                "isbn": edition_details.get("isbn"),
            },
        }

        cache.set(cache_key, data)

    return data


BOOK_FIELDS = """
    fragment BookSummary on books {
      id title release_date pages rating cached_image(path: "url")
      contributions { contribution author { id name } }
      book_series { position series { id name } }
    }
"""
CATALOG_QUERIES = {
    "author": """
        query AuthorBooks($id: Int!, $limit: Int!, $offset: Int!) {
          profile: authors_by_pk(id: $id) { name slug description: bio image { url } }
          books(where: {canonical_id: {_is_null: true}, contributions: {
              author_id: {_eq: $id},
              _or: [{contribution: {_eq: "Author"}}, {contribution: {_is_null: true}}]
          }}, order_by: [{users_count: desc_nulls_last}, {id: asc}],
          limit: $limit, offset: $offset) { ...BookSummary }
        }
    """,
    "series": """
        query SeriesBooks($id: Int!, $limit: Int!, $offset: Int!) {
          profile: series_by_pk(id: $id) { name slug description }
          book_series(where: {
            series_id: {_eq: $id}, book: {canonical_id: {_is_null: true}}
          },
          order_by: [{position: asc_nulls_last}, {book_id: asc}],
          limit: $limit, offset: $offset) { position book { ...BookSummary } }
        }
    """,
}


def _summary(row):
    """Return the fields shared by catalog cards and release previews."""
    return {
        "media_id": str(row["id"]),
        "media_type": MediaTypes.BOOK.value,
        "source": Sources.HARDCOVER.value,
        "title": row["title"],
        "image": row.get("cached_image") or settings.IMG_NONE,
        "release_date": row.get("release_date"),
        "authors": _authors(row),
    }


def catalog(kind, catalog_id, page=1):
    """Browse one exact author or series, including books outside the library."""
    key = f"hardcover_catalog_{kind}_{catalog_id}_{page}"
    result = cache.get(key)
    if result is not None:
        return result
    size = settings.PER_PAGE
    data = _graphql(
        CATALOG_QUERIES[kind] + BOOK_FIELDS,
        id=catalog_id,
        limit=size + 1,
        offset=(page - 1) * size,
    )
    if not data["profile"]:
        services.raise_not_found_error(Sources.HARDCOVER, catalog_id, kind)
    rows = data["books"] if kind == "author" else data["book_series"]
    books = []
    for row in rows[:size]:
        book_data = row if kind == "author" else row["book"]
        if book_data:
            books.append(
                {
                    **_summary(book_data),
                    "score": get_ratings(book_data.get("rating")),
                    "pages": book_data.get("pages"),
                    "series": _series(book_data),
                    "position": row.get("position"),
                }
            )
    result = {
        **data["profile"],
        "books": books,
        "page": page,
        "has_next": len(rows) > size,
    }
    cache.set(key, result)
    return result


def upcoming(kind, catalog_id):
    """Fetch all dated future releases for a follow, in publication order."""
    where = {
        "canonical_id": {"_is_null": True},
        "release_date": {"_gt": timezone.localdate().isoformat()},
    }
    if kind == "author":
        where["contributions"] = {
            "author_id": {"_eq": catalog_id},
            "_or": [
                {"contribution": {"_eq": "Author"}},
                {"contribution": {"_is_null": True}},
            ],
        }
    else:
        where["book_series"] = {"series_id": {"_eq": catalog_id}}
    query = """
        query Upcoming($where: books_bool_exp!, $offset: Int!, $limit: Int!) {
          books(where: $where, order_by: [{release_date: asc}, {id: asc}],
                offset: $offset, limit: $limit) {
            id title release_date cached_image(path: "url") cached_tags(path: "Genre")
            contributions { contribution author { id name } }
          }
        }
    """
    results = []
    while True:
        rows = _graphql(
            query, where=where, offset=len(results), limit=settings.PER_PAGE
        )["books"]
        results.extend(
            {**_summary(row), "genres": get_tags(row.get("cached_tags")) or []}
            for row in rows
        )
        if len(rows) < settings.PER_PAGE:
            return results


def get_tags(tags_data):
    """Get processed tags/genres from API data."""
    if not tags_data:
        return None
    return [tag["tag"] for tag in tags_data]


def get_ratings(rating_data):
    """Get processed rating from API data."""
    if not rating_data:
        return None
    return round(float(rating_data) * 2, 1)


def get_edition_details(edition_data):
    """Get processed edition details from API data."""
    if not edition_data:
        return {}

    isbns = []
    if edition_data.get("isbn_10"):
        isbns.append(edition_data["isbn_10"])
    if edition_data.get("isbn_13"):
        isbns.append(edition_data["isbn_13"])

    publisher_name = None
    if edition_data.get("publisher"):
        publisher_name = edition_data["publisher"].get("name")

    return {
        "format": edition_data.get("edition_format") or "Unknown",
        "publisher": publisher_name,
        "isbn": isbns or None,
        "release_date": edition_data.get("release_date"),
    }


def get_image_url(response):
    """Get the cover image URL for a book."""
    if response.get("image") and response["image"].get("url"):
        return response["image"]["url"]
    return settings.IMG_NONE
