import logging
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import lru_cache
from itertools import count
from typing import Union, Dict, Set, Collection, Optional, Callable
import uuid
from curl_adapter import CurlCffiAdapter
import os

import click

from mloader.constants import PageType
from mloader.exporter import ExporterBase
from mloader.response_pb2 import (
    Response,
    MangaViewer,
    TitleDetailView,
    Chapter,
    Title,
)
from mloader.utils import (
    CustomSession,
    chapter_name_to_int,
    random_browser_headers,
)

log = logging.getLogger()

MangaList = Dict[int, Set[int]]  # Title ID: Set[Chapter ID]


class MangaLoader:
    def __init__(
        self,
        exporter: Callable[[Title, Chapter, Optional[Chapter]], ExporterBase],
        quality: str = "super_high",
        split: bool = False,
    ):
        self.exporter = exporter
        self.quality = quality
        self.split = split
        try:
            self.workers = int(os.getenv("MAX_WORKERS", 8))
        except (TypeError, ValueError):
            log.warning("Invalid worker count, reverting to default (8)")
            self.workers = 8
        if self.workers < 1:
            log.warning("Invalid worker count, reverting to default (8)")
            self.workers = 8
        elif self.workers > 32:
            log.warning(f"{self.workers} workers requested, capping to 32")
            self.workers = 32
        elif self.workers > 8:
            log.warning(f"Running with {self.workers} workers")
        if self.workers > 8:
            log.warning("Too many workers may lead to throttling from MangaPlus")
        self._api_url = os.getenv("MANGAPLUS_URL") or "https://jumpg-webapi.tokyo-cdn.com"
        session = CustomSession()
        session.mount("http://", CurlCffiAdapter())
        session.mount("https://", CurlCffiAdapter())
        self.session = session
        self.session.headers.update(random_browser_headers())
        self.session.headers.update(
            {
                "Session-Token": str(uuid.uuid1())
            }
        )

    def _decrypt_image(self, url: str, encryption_hex: str, viewer_token: str) -> bytearray:
        # Token must come from the same viewer response as the url, else 403
        resp = self.session.get(url, headers={"Plus-Vw-Token": viewer_token})
        # Don't save an error page as an image once retries run out
        resp.raise_for_status()
        data = resp.content
        key = bytes.fromhex(encryption_hex)
        # XOR the whole buffer as one big int instead of a slow per-byte Python loop
        repeated_key = (key * (len(data) // len(key) + 1))[: len(data)]
        decrypted = int.from_bytes(data, "big") ^ int.from_bytes(repeated_key, "big")
        return bytearray(decrypted.to_bytes(len(data), "big"))

    @lru_cache(None)
    def _load_pages(self, chapter_id: Union[str, int]) -> MangaViewer:
        resp = self.session.get(
            f"{self._api_url}/api/manga_viewer_v3",
            params={
                "chapter_id": chapter_id,
                "split": "yes" if self.split else "no",
                "img_quality": self.quality,
            },
        )
        return Response.FromString(resp.content).success.manga_viewer

    @lru_cache(None)
    def _get_title_details(self, title_id: Union[str, int]) -> TitleDetailView:
        resp = self.session.get(
            f"{self._api_url}/api/title_detailV4", params={"title_id": title_id}
        )
        return Response.FromString(resp.content).success.title_detail_view

    def _normalize_ids(
        self,
        title_ids: Collection[int],
        chapter_ids: Collection[int],
        min_chapter: int,
        max_chapter: int,
        last_chapter: bool = False,
    ) -> MangaList:
        if not any((title_ids, chapter_ids)):
            raise ValueError("Expected at least one title or chapter id")
        title_ids = set(title_ids or [])
        chapter_ids = set(chapter_ids or [])
        mangas = {}
        chapter_meta = namedtuple("ChapterMeta", "id name")
        for cid in chapter_ids:
            viewer = self._load_pages(cid)
            title_id = viewer.title_id
            # Fetching details for this chapter also downloads all other
            # visible chapters for the same title.
            if title_id in title_ids:
                title_ids.remove(title_id)
                mangas.setdefault(title_id, []).extend(
                    chapter_meta(c.chapter_id, c.name) for c in viewer.chapters
                )
            else:
                mangas.setdefault(title_id, []).append(
                    chapter_meta(viewer.chapter_id, viewer.chapter_name)
                )

        for tid in title_ids:
            details = self._get_title_details(tid)
            mangas[tid] = [
                chapter_meta(item.chapter.chapter_id, item.chapter.name)
                # Skipping hidden_chapters, since they are unavailable
                for item in details.chapter_list
                if item.HasField("chapter")
            ]

        for tid in mangas:
            if last_chapter:
                chapters = mangas[tid][-1:]
            else:
                chapters = [
                    c
                    for c in mangas[tid]
                    if min_chapter
                    <= (chapter_name_to_int(c.name) or 0)
                    <= max_chapter
                ]

            mangas[tid] = set(c.id for c in chapters)

        return mangas

    def _download(self, manga_list: MangaList):
        manga_num = len(manga_list)
        for title_index, (title_id, chapters) in enumerate(
            manga_list.items(), 1
        ):
            title = self._get_title_details(title_id).title

            title_name = title.name
            log.info(f"{title_index}/{manga_num}) Manga: {title_name}")
            log.info("    Author: %s", title.author)

            chapter_num = len(chapters)
            for chapter_index, chapter_id in enumerate(sorted(chapters), 1):
                viewer = self._load_pages(chapter_id)
                chapter = viewer.pages[-1].last_page.current_chapter
                next_chapter = viewer.pages[-1].last_page.next_chapter
                next_chapter = (
                    next_chapter if next_chapter.chapter_id != 0 else None
                )
                chapter_name = viewer.chapter_name
                log.info(
                    f"    {chapter_index}/{chapter_num}) "
                    f"Chapter {chapter_name}: {chapter.sub_title}"
                )
                exporter = self.exporter(
                    title=title, chapter=chapter, next_chapter=next_chapter
                )
                pages = [
                    p.manga_page for p in viewer.pages if p.manga_page.image_url
                ]

                try:
                    with click.progressbar(
                        length=len(pages), label=chapter_name, show_pos=True
                    ) as pbar:
                        page_counter = count()
                        futures = {}
                        completed_images = {}
                        next_to_write = 0

                        with ThreadPoolExecutor(max_workers=self.workers) as executor:
                            for page_number, (page_index, page) in enumerate(
                                zip(page_counter, pages)
                            ):
                                if PageType(page.type) == PageType.double:
                                    page_index = range(page_index, next(page_counter))

                                if exporter.skip_image(page_index):
                                    completed_images[page_number] = None
                                    pbar.update(1)

                                    while next_to_write in completed_images:
                                        completed_image = completed_images.pop(
                                            next_to_write
                                        )
                                        if completed_image is not None:
                                            image_index, image_blob = completed_image
                                            exporter.add_image(image_blob, image_index)
                                        next_to_write += 1
                                    continue

                                future = executor.submit(
                                    self._decrypt_image,
                                    page.image_url,
                                    page.encryption_key,
                                    viewer.viewer_token,
                                )
                                futures[future] = (page_number, page_index)

                            try:
                                for future in as_completed(futures):
                                    page_number, page_index = futures[future]
                                    completed_images[page_number] = (
                                        page_index,
                                        future.result(),
                                    )
                                    pbar.update(1)

                                    while next_to_write in completed_images:
                                        completed_image = completed_images.pop(
                                            next_to_write
                                        )
                                        if completed_image is not None:
                                            image_index, image_blob = completed_image
                                            exporter.add_image(image_blob, image_index)
                                        next_to_write += 1
                            except BaseException:
                                executor.shutdown(wait=False, cancel_futures=True)
                                raise

                    exporter.close()
                except BaseException:
                    exporter.abort()
                    raise

    def download(
        self,
        *,
        title_ids: Optional[Collection[int]] = None,
        chapter_ids: Optional[Collection[int]] = None,
        min_chapter: int,
        max_chapter: int,
        last_chapter: bool = False,
    ):
        manga_list = self._normalize_ids(
            title_ids, chapter_ids, min_chapter, max_chapter, last_chapter
        )
        self._download(manga_list)
