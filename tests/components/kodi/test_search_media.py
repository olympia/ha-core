"""Tests for searching the library of Kodi."""

from typing import Any
from unittest.mock import MagicMock

from jsonrpc_base.jsonrpc import ProtocolError, TransportError
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    BrowseMedia,
    MediaClass,
    MediaPlayerService,
    MediaPlayerServiceArgument,
    MediaType,
    SearchError,
)
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from . import setup_integration

ENTITY_ID = "media_player.name"

# One item of each type, as Kodi returns them for the search text "lake"
REPLIES: dict[str, dict[str, Any]] = {
    "get_movies": {
        "movies": [{"movieid": 1, "label": "Lake House", "art": {}, "thumbnail": ""}]
    },
    "get_tv_shows": {
        "tvshows": [
            {"tvshowid": 2, "label": "Lake Town", "art": {"poster": "image://show/"}}
        ]
    },
    "get_artists": {
        "artists": [{"artistid": 3, "label": "Lake Band", "art": {}, "thumbnail": ""}]
    },
    "get_albums": {
        "albums": [
            {"albumid": 4, "label": "Lake Songs", "art": {}, "thumbnail": "image://a/"}
        ]
    },
    "get_songs": {
        "songs": [{"songid": 5, "label": "By the Lake", "art": {}, "thumbnail": ""}]
    },
    "get_episodes": {
        "episodes": [
            {"episodeid": 6, "label": "The Lake", "art": {}, "thumbnail": "image://e/"}
        ]
    },
}
SEARCHED_FIELDS = {
    "get_movies": ["title", "originaltitle"],
    "get_tv_shows": ["title", "originaltitle"],
    "get_artists": ["artist"],
    "get_albums": ["album"],
    "get_songs": ["title"],
    "get_episodes": ["title"],
}


@pytest.fixture(autouse=True)
def library(mock_kodi: MagicMock) -> None:
    """Fill the library of Kodi."""
    for method, reply in REPLIES.items():
        getattr(mock_kodi, method).return_value = reply


async def search_media(
    hass: HomeAssistant, search_query: str, **data: Any
) -> list[BrowseMedia]:
    """Search the library with the action."""
    response = await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.SEARCH_MEDIA,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            MediaPlayerServiceArgument.SEARCH_QUERY: search_query,
            **data,
        },
        blocking=True,
        return_response=True,
    )
    return response[ENTITY_ID].result


async def test_search_whole_library(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_kodi: MagicMock
) -> None:
    """Test a search asks Kodi for every type and returns items that can be played."""
    await setup_integration(hass, mock_config_entry)

    result = await search_media(hass, " lake ")

    assert [
        (item.media_class, item.media_content_type, item.media_content_id, item.title)
        for item in result
    ] == [
        (MediaClass.MOVIE, MediaType.MOVIE, "1", "Lake House"),
        (MediaClass.TV_SHOW, MediaType.TVSHOW, "2", "Lake Town"),
        (MediaClass.ARTIST, MediaType.ARTIST, "3", "Lake Band"),
        (MediaClass.ALBUM, MediaType.ALBUM, "4", "Lake Songs"),
        (MediaClass.TRACK, MediaType.TRACK, "5", "By the Lake"),
        (MediaClass.EPISODE, MediaType.EPISODE, "6", "The Lake"),
    ]
    assert all(item.can_play for item in result)
    for method, fields in SEARCHED_FIELDS.items():
        request = getattr(mock_kodi, method)
        request.assert_awaited_once()
        assert request.await_args.kwargs == {
            "properties": ["thumbnail", "art"],
            "filter": {
                "or": [
                    {"field": field, "operator": "contains", "value": "lake"}
                    for field in fields
                ]
            },
            "limits": {"start": 0, "end": 100},
        }
    assert mock_kodi.get_episodes.await_args.args == (None, None)


async def test_images_go_through_the_image_proxy(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test a result has an image only when Kodi has one, without the Kodi URL."""
    await setup_integration(hass, mock_config_entry)

    result = await search_media(hass, "lake")

    proxy = f"/api/media_player_proxy/{ENTITY_ID}/browse_media"
    assert [item.thumbnail and item.thumbnail.partition("?")[0] for item in result] == [
        None,
        f"{proxy}/tvshow/2",
        None,
        f"{proxy}/album/4",
        None,
        f"{proxy}/episode/6",
    ]


@pytest.mark.parametrize(
    ("media_filter_classes", "titles"),
    [
        pytest.param([MediaClass.ALBUM], ["Lake Songs"], id="one_class"),
        pytest.param(
            [MediaClass.EPISODE, MediaClass.MOVIE],
            ["Lake House", "The Lake"],
            id="two_classes",
        ),
        pytest.param([MediaClass.PODCAST], [], id="class_kodi_does_not_have"),
    ],
)
async def test_filter_by_media_class(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    media_filter_classes: list[MediaClass],
    titles: list[str],
) -> None:
    """Test Kodi is only asked for the media classes of the filter."""
    await setup_integration(hass, mock_config_entry)

    result = await search_media(
        hass,
        "lake",
        **{MediaPlayerServiceArgument.MEDIA_FILTER_CLASSES: media_filter_classes},
    )

    assert [item.title for item in result] == titles
    assert sum(getattr(mock_kodi, method).await_count for method in REPLIES) == len(
        titles
    )


async def test_exact_matches_come_first(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_kodi: MagicMock
) -> None:
    """Test exact matches are ahead of the others, which keep their order."""
    mock_kodi.get_movies.return_value = {
        "movies": [
            {"movieid": 1, "label": "Lake House", "art": {}},
            {"movieid": 7, "label": "LAKE", "art": {}},
        ]
    }
    mock_kodi.get_songs.return_value = {
        "songs": [{"songid": 8, "label": "Lake", "art": {}}]
    }
    await setup_integration(hass, mock_config_entry)

    result = await search_media(hass, "Lake")

    assert [item.title for item in result] == [
        "LAKE",
        "Lake",
        "Lake House",
        "Lake Town",
        "Lake Band",
        "Lake Songs",
        "The Lake",
    ]


async def test_nothing_found(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_kodi: MagicMock
) -> None:
    """Test a search without a match returns no items."""
    for method, key in (
        ("get_movies", "movies"),
        ("get_tv_shows", "tvshows"),
        ("get_episodes", "episodes"),
    ):
        getattr(mock_kodi, method).return_value = {key: []}
    # Kodi leaves out the list when no album, artist or song matches
    for method in ("get_albums", "get_artists", "get_songs"):
        getattr(mock_kodi, method).return_value = {
            "limits": {"start": 0, "end": 0, "total": 0}
        }
    await setup_integration(hass, mock_config_entry)

    assert await search_media(hass, "lake") == []


@pytest.mark.parametrize(
    ("search_query", "data", "translation_key"),
    [
        pytest.param("  ", {}, "empty_search_query", id="blank_text"),
        pytest.param(
            "lake",
            {MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MOVIE},
            "search_folder_not_supported",
            id="content_type",
        ),
        pytest.param(
            "lake",
            {MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "2"},
            "search_folder_not_supported",
            id="content_id",
        ),
    ],
)
async def test_invalid_search(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    search_query: str,
    data: dict[str, str],
    translation_key: str,
) -> None:
    """Test a search that Kodi cannot do is rejected without a request."""
    await setup_integration(hass, mock_config_entry)

    with pytest.raises(ServiceValidationError) as exc_info:
        await search_media(hass, search_query, **data)

    assert exc_info.value.translation_key == translation_key
    mock_kodi.get_movies.assert_not_awaited()


@pytest.mark.parametrize(
    ("error", "translation_key"),
    [
        pytest.param(TransportError("Timeout"), "communication_error", id="transport"),
        pytest.param(
            ProtocolError(-32100, "Failed to execute method."),
            "kodi_error",
            id="protocol",
        ),
    ],
)
async def test_kodi_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_kodi: MagicMock,
    error: Exception,
    translation_key: str,
) -> None:
    """Test a failed request ends the search with a translated error."""
    mock_kodi.get_albums.side_effect = error
    await setup_integration(hass, mock_config_entry)

    with pytest.raises(SearchError) as exc_info:
        await search_media(hass, "lake")

    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.__cause__ is error
    mock_kodi.get_songs.assert_not_awaited()


@pytest.mark.parametrize(
    ("media_filter_classes", "titles"),
    [
        pytest.param(["tv_show"], ["Lake Town"], id="filter"),
        pytest.param(
            [],
            [
                "Lake House",
                "Lake Town",
                "Lake Band",
                "Lake Songs",
                "By the Lake",
                "The Lake",
            ],
            id="no_filter",
        ),
    ],
)
async def test_search_from_the_media_browser(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_config_entry: MockConfigEntry,
    media_filter_classes: list[str],
    titles: list[str],
) -> None:
    """Test the media browser can search its first page."""
    await setup_integration(hass, mock_config_entry)
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {"type": "media_player/browse_media", "entity_id": ENTITY_ID}
    )
    page = (await client.receive_json())["result"]

    assert page["can_search"] is True
    assert set(page["search_media_classes"]) == {
        "movie",
        "tv_show",
        "artist",
        "album",
        "track",
        "episode",
    }
    assert not any(child["can_search"] for child in page["children"])

    await client.send_json_auto_id(
        {
            "type": "media_player/search_media",
            "entity_id": ENTITY_ID,
            "media_content_type": page["media_content_type"],
            "media_content_id": page["media_content_id"],
            "search_query": "lake",
            "media_filter_classes": media_filter_classes,
        }
    )
    reply = await client.receive_json()

    assert reply["success"]
    assert [item["title"] for item in reply["result"]["result"]] == titles
