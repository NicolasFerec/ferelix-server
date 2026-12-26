package app.ferelix

import kotlinx.serialization.json.JsonArray
import org.junit.Assert.*
import org.junit.Test

class CatalogueTest {
    @Test
    fun libraryCoversUseDistinctPortraitsFromTheirOwnShelves() {
        fun film(id: Int) = json("kind" to "movie", "poster_url" to "/poster/$id")
        fun row(id: Int, vararg cards: Obj) =
            ShelfData("row:$id", "Films", cards.toList(), json("library_id" to id))
        val still = json("kind" to "episode", "poster_url" to "/still")
        val shelves =
            listOf(
                row(1, film(1)),
                row(2, still, film(2), film(2)),
                row(2, film(3), film(4)),
            )
        assertEquals(listOf("/poster/2", "/poster/3"), shelves.libraryPosters(2, 200))
        assertTrue(shelves.libraryPosters(3, 200).isEmpty())
    }

    @Test
    fun onlyAReadyNextEpisodeCanBePlayed() {
        val item = json("id" to 12, "title" to "Next")
        fun result(status: String) =
            json(
                "status" to status,
                "item" to item,
                "media_file_id" to 22,
                "position_seconds" to 12.5,
            )
        assertEquals(DetailPlayback(item, 22, 12500), result("ready").readyEpisode())
        for (status in listOf("missing", "unknown_order", "upcoming", "complete")) assertNull(
            result(status).readyEpisode()
        )
        assertNull(json("status" to "ready", "item" to item).readyEpisode())
    }

    @Test
    fun resolvedEpisodeRatingTargetsTheEpisodeNotTheSeason() {
        val detail = json("kind" to "episode", "parent_id" to 6, "episode_number" to 12, "id" to 81)
        assertEquals("profile/ratings/81", detail.ratingPath())
    }

    @Test
    fun clearingARatingSendsExplicitNullFromProfileAndDetails() {
        assertEquals("{\"stars\":null}", ratingPayload(null).toString())
        assertEquals(ratingPayload(null), ratingPayload(0))
        assertEquals(json("stars" to 4), ratingPayload(4))
    }

    @Test
    fun shelfLinksKeepFiltersAndLegacyRowIds() {
        val filters =
            json(
                "genres" to JsonArray(listOf(kotlinx.serialization.json.JsonPrimitive("A & B"))),
                "available_titles" to true,
            )
        val row = json("browse" to json("catalogue" to filters))
        assertEquals("&genres=A+%26+B&available_titles=true", row.rowCriteria())
        assertEquals("&row_id=24", json("playlist_id" to 24).rowCriteria())
    }

    @Test
    fun separatesProviderAndLocalIds() {
        assertEquals("remote/movie/81", json("key" to "tmdb:movie:81").workCard()!!.destination())
        assertEquals(
            "item/6",
            json("key" to "tmdb:movie:81", "item_id" to 6).workCard()!!.destination(),
        )
        assertEquals(
            "episode/6/12",
            json("remote" to true, "kind" to "episode", "parent_id" to 6, "episode_number" to 12)
                .destination(),
        )
        assertEquals("person/12", personCard(12).destination())
        assertNull(json("source" to "local", "id" to 12).personId())
    }

    @Test
    fun filtersUseTypedServerFields() {
        assertEquals("&year_from=1990&year_to=1999", facetQuery("decade", "1990"))
        assertEquals("&actor=A+%26+B", facetQuery("actor", "A & B"))
        assertNull(FilterRule("score", "gt", "101").payload())
        assertEquals(
            json("field" to "year", "op" to "lt", "other" to "added_year"),
            FilterRule("year", "lt", other = "added_year").payload(),
        )
        assertEquals(
            json("field" to "watched", "op" to "eq", "value" to false),
            FilterRule("watched", "eq", "false").payload(),
        )
    }

    @Test
    fun minutesLeftUseEpisodeBoundsAndRoundUp() {
        assertEquals(
            45,
            remainingMinutes(json("duration_seconds" to 6000, "remaining_seconds" to 2690)),
        )
        assertEquals(1, remainingMinutes(json("duration_seconds" to 120, "position_seconds" to 61)))
        assertEquals(
            0,
            remainingMinutes(json("duration_seconds" to 120, "position_seconds" to 121)),
        )
    }

    @Test
    fun prefetchStaysBeyondVisibleCardsAndWithinTheShelf() {
        assertEquals(listOf(8, 9, 10, 11), ahead(3, 7, 20, false).toList())
        assertEquals(listOf(2, 1, 0), ahead(3, 7, 20, true).toList())
        assertEquals(listOf(9, 8, 7, 6), ahead(10, 15, 20, true).toList())
        assertTrue(ahead(0, 3, 4, false).isEmpty())
        assertTrue(ahead(0, 3, 4, true).isEmpty())
    }

    @Test
    fun alphabetSkipsEmptyLettersAndCountsFromEitherEnd() {
        val counts = json("#" to 3, "B" to 104, "Z" to 2)
        val forward = alphabet(counts, false)
        assertEquals(27, forward.size)
        assertEquals(Letter("A", 3, 0), forward[1])
        assertEquals(Letter("Z", 107, 2), forward.last())
        val reverse = alphabet(counts, true)
        assertEquals(Letter("B", 2, 104), reverse.first { it.label == "B" })
        assertEquals(Letter("#", 106, 3), reverse.last())
    }

    @Test
    fun collectionsAreNotFilteredAsPlayableFiles() {
        assertEquals("library_id=4&kind=collection", libraryScope("4", "collection", 0))
        assertTrue("watched=true" in libraryScope("4", "movie", 2))
    }

    @Test
    fun homeSnapshotLimitsRowsAndOmitsLibraryPaths() {
        val cards = (1..30).map { json("id" to it) }
        val state =
            HomeState(
                listOf(
                    json(
                        "id" to 5,
                        "name" to "Shows",
                        "path" to "/private",
                        "library_type" to "tv_show",
                    )
                ),
                (1..14).map { ShelfData("row:$it", "Shows", cards) },
                loaded = true,
            )
        val snapshot = state.snapshot("en")
        assertFalse(snapshot.toString().contains("/private"))
        assertNull(snapshot.homeState("fr"))
        val restored = requireNotNull(snapshot.homeState("en"))
        assertTrue(restored.loaded)
        assertEquals(12, restored.shelves.size)
        assertEquals(cards.take(20), restored.shelves.first().cards)
        assertEquals("Shows", restored.libraries.first().str("name"))
    }

    @Test
    fun libraryGridsOnlyQueryAvailableTitles() {
        for (kind in listOf("movie", "series")) {
            for (unwatched in listOf(true, false)) {
                val params = libraryScope("3", kind, if (unwatched) 1 else 0).split("&")
                assertTrue("available_titles=true" in params)
                assertTrue("kind=$kind" in params)
                assertEquals(unwatched, "watched=false" in params)
            }
        }
    }

    @Test
    fun cardReleaseDateMatchesWebLocale() {
        assertEquals("6 déc. 2017", releaseDate("2017-12-06", java.util.Locale.FRANCE))
        assertEquals("Dec 6, 2017", releaseDate("2017-12-06", java.util.Locale.US))
        assertEquals("", releaseDate("", java.util.Locale.FRANCE))
    }

    @Test
    fun resumeShowsSeriesArtworkAndNameWhileKeepingEpisodeIdentity() {
        val episode =
            json(
                "kind" to "episode",
                "id" to 7,
                "title" to "Pilot",
                "episode_number" to 1,
                "poster_url" to "/still",
                "series_preview" to json("title" to "Happy!", "poster_url" to "/poster"),
            )
        assertEquals(PosterInfo("Happy!", "/poster", false), episode.posterInfo())
        val file = Obj(episode - "kind" + json("item_kind" to "episode"))
        assertEquals(PosterInfo("Happy!", "/poster", false), file.posterInfo(home = true))
        assertEquals("/poster", episode.detailSeriesPoster())
        assertEquals(7, episode.int("id"))
    }

    @Test
    fun regularEpisodesKeepTheirStillAndMoviesStayPortrait() {
        val episode =
            json(
                "kind" to "episode",
                "title" to "Pilot",
                "episode_number" to 1,
                "poster_url" to "/still",
            )
        assertEquals(PosterInfo("Pilot", "/still", true), episode.posterInfo())
        assertEquals(PosterInfo("Pilot", "/still", false), episode.posterInfo(home = true))
        assertEquals(null, episode.detailSeriesPoster())
        val movie = json("kind" to "movie", "title" to "Matrix", "poster_url" to "/film")
        assertEquals(PosterInfo("Matrix", "/film", false), movie.posterInfo())
    }

    @Test
    fun castGroupsRolesAndSeparatesDirectors() {
        val item =
            json(
                "credits" to
                    JsonArray(
                        listOf(
                            json("id" to 4, "name" to "A", "group" to "cast", "role" to "One"),
                            json(
                                "id" to 4,
                                "name" to "A",
                                "department" to "Acting",
                                "character" to "Two",
                                "portrait_url" to "/api/v1/items/3/portraits/a",
                            ),
                            json("name" to "B", "group" to "director", "role" to "Director"),
                            json("name" to "C", "department" to "Production", "job" to "Producer"),
                        )
                    )
            )
        assertEquals(listOf(Actor("A", "One · Two", "/api/v1/items/3/portraits/a")), item.cast())
        assertEquals(listOf("B"), item.directors())
    }

    @Test
    fun watchlistUsesTheCorrectIdentity() {
        val film = json("kind" to "movie", "playable_file_id" to 42, "id" to 7)
        assertEquals("users/me/watchlist/42", film.watchlistPath(false))
        assertEquals("users/me/watchlist/7", json("id" to 7).watchlistPath(true))
        assertEquals(
            "users/me/followed/movie/100",
            json("kind" to "movie", "followed_tmdb_id" to 100, "playable_file_id" to 42)
                .watchlistPath(false),
        )
        assertEquals(
            "users/me/followed/series/64",
            json("kind" to "series", "provider_ids" to json("tmdb" to "64")).watchlistPath(false),
        )
        assertNull(json("kind" to "season", "id" to 32).watchlistPath(false))
    }

    @Test
    fun seasonBrowsingKeepsTheResumeFileAndPosition() {
        val series = json("id" to 100, "kind" to "series", "episode_layout" to "seasons")
        val seasons = listOf(0, 1, 2).map { json("id" to 10 + it, "season_number" to it) }
        val episode =
            json(
                "id" to 23,
                "title" to "Pilot",
                "parent_id" to 12,
                "season_number" to 2,
                "episode_number" to 1,
                "playable_file_id" to 78,
            )
        val next = json("status" to "ready", "item" to episode, "position_seconds" to 15.75)
        assertEquals(11, series.seasonFor(seasons, null, null))
        assertEquals(12, series.seasonFor(seasons, null, episode))
        assertEquals(11, series.seasonFor(seasons, 11, episode))
        assertEquals(DetailPlayback(episode, 78, 15750), series.playbackTarget(next))
        assertEquals("S2 · E1 · Pilot", series.playbackTarget(next)!!.item.episodeTitle())
    }

    @Test
    fun collectionPlaysTheChosenMovieOnlyWhenReady() {
        val collection = json("kind" to "collection", "watched_member_count" to 1)
        val movie = json("id" to 9, "kind" to "movie", "title" to "Movie", "playable_file_id" to 20)
        val next = json("status" to "ready", "item" to movie)
        assertEquals(DetailPlayback(movie, 20, 0), collection.playbackTarget(next))
        assertEquals("Movie", movie.episodeTitle())
        assertEquals(R.string.continue_next, collection.playLabel(false))
        assertEquals(R.string.continue_play, collection.playLabel(true))
        for (status in listOf("complete", "upcoming", "missing", "unknown_order")) {
            assertNull(
                collection.playbackTarget(
                    json("status" to status, "item" to movie, "media_file_id" to 20)
                )
            )
        }
    }

    @Test
    fun filmographyPreservesGroupRolesAndLocalDestinations() {
        val work =
            json(
                "key" to "tmdb:movie:100",
                "item_id" to 42,
                "credits" to
                    json(
                        "cast" to
                            JsonArray(
                                listOf(kotlinx.serialization.json.JsonPrimitive("Character"))
                            ),
                        "crew" to
                            JsonArray(listOf(kotlinx.serialization.json.JsonPrimitive("Director"))),
                    ),
            )
        val local = json("id" to 42, "title" to "Film", "kind" to "movie")
        val filmography =
            Filmography(
                json(
                    "works" to JsonArray(listOf(work, work)),
                    "available" to JsonArray(listOf(local)),
                )
            )
        assertEquals(42, filmography.available.single().int("id"))
        assertEquals(
            listOf("Character", "Director"),
            filmography.groups.map { it.single().str("role_label") },
        )
        assertTrue(filmography.groups.all { it.single().destination() == "item/42" })
    }
}
