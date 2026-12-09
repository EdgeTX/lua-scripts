#!/usr/bin/env python3
"""
Generate a static gallery website for EdgeTX Lua scripts.

Reads scripts.json, processes images (copy local, preserve URLs),
and generates a self-contained index.html with Tailwind + Alpine.js.
"""

import json
import re
import sys
import argparse
import shutil
import xml.etree.ElementTree as ET
from html import escape
from pathlib import Path

# Entries whose "added" (or "updated") date is within this many days of the
# viewer's current date get a "New" (or "Updated") badge. Computed in the
# browser, so badges expire on their own even if the site isn't rebuilt.
NEW_DAYS = 60

# How many of the most recently added entries go into feed.xml.
FEED_SIZE = 30

DEFAULT_SITE_URL = 'https://edgetx.org/lua-scripts/'

# GitHub repo behind the gallery: its issue forms are how scripts are
# submitted and entries corrected.
REPO_URL = 'https://github.com/EdgeTX/lua-scripts'

def load_scripts(scripts_json_path: Path) -> list:
    """Load and validate scripts.json."""
    if not scripts_json_path.exists():
        print(f"Error: {scripts_json_path} not found", file=sys.stderr)
        sys.exit(1)

    with open(scripts_json_path, 'r', encoding='utf-8') as f:
        scripts = json.load(f)

    if not isinstance(scripts, list):
        print("Error: scripts.json must be an array", file=sys.stderr)
        sys.exit(1)

    return scripts


def process_images(scripts: list, assets_dir: Path, output_dir: Path) -> None:
    """
    Process images for each script:
    - Copy local files from assets_dir to output_dir/images/
    - Preserve external URLs (http/https)
    - Update script['images'] with new paths
    """
    images_output = output_dir / "images"
    images_output.mkdir(parents=True, exist_ok=True)

    for script in scripts:
        if 'images' not in script:
            script['images'] = []
            continue

        processed_images = []

        for image_path in script['images']:
            # External URL: keep as-is
            if image_path.startswith('http://') or image_path.startswith('https://'):
                processed_images.append(image_path)
                continue

            # Local file: copy and rewrite path
            # image_path is repo-relative (e.g. "ASSETS/foo/shot.jpg"),
            # so resolve from assets_dir's parent (the repo root), not assets_dir itself.
            repo_root = assets_dir.parent.resolve()
            source_path = (repo_root / image_path).resolve()

            # Reject paths outside the repository root
            try:
                source_path.relative_to(repo_root)
            except ValueError:
                print(
                    f"Warning: Skipping out-of-repo image path for '{script.get('name', 'unknown')}': {image_path}",
                    file=sys.stderr
                )
                continue

            if not source_path.exists():
                print(
                    f"Warning: Image not found for '{script.get('name', 'unknown')}': {image_path}",
                    file=sys.stderr
                )
                continue

            # Compute destination: preserve full relative subdirectory structure
            # e.g., ASSETS/foo/bar/screenshot-1.jpg -> images/ASSETS/foo/bar/screenshot-1.jpg
            relative_path = Path(image_path)
            dest_path = images_output / relative_path
            dest_path.parent.mkdir(parents=True, exist_ok=True)

            try:
                shutil.copy2(source_path, dest_path)
                # Store relative path from the perspective of output_dir root
                new_image_path = str(dest_path.relative_to(output_dir)).replace('\\', '/')
                processed_images.append(new_image_path)
            except OSError as e:
                print(
                    f"Warning: Failed to copy image '{image_path}' for '{script.get('name', 'unknown')}': {e}",
                    file=sys.stderr
                )

        script['images'] = processed_images


def get_categories(scripts: list) -> list:
    """Extract and sort unique categories."""
    categories = set()
    for script in scripts:
        if 'category' in script:
            categories.add(script['category'])
    return sorted(categories)


def get_all_tags(scripts: list) -> list:
    """Extract and sort unique tags across all scripts."""
    tags = set()
    for script in scripts:
        if 'tags' in script and isinstance(script['tags'], list):
            tags.update(script['tags'])
    return sorted(tags)


def _slug(name: str) -> str:
    return re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-') or 'entry'


def generate_feed(scripts: list, site_url: str) -> bytes:
    """
    Build an Atom feed of the most recently added entries (those with an
    "added" date). Image paths must already be processed (see
    process_images), so local ones are made absolute against site_url.
    """
    site_url = site_url.rstrip('/') + '/'
    dated = sorted(
        (s for s in scripts if s.get('added')),
        key=lambda s: (s['added'], s['name'].lower()),
        reverse=True,
    )[:FEED_SIZE]

    ns = 'http://www.w3.org/2005/Atom'
    ET.register_namespace('', ns)

    def sub(parent, tag, text=None, **attrs):
        el = ET.SubElement(parent, f'{{{ns}}}{tag}', attrs)
        if text is not None:
            el.text = text
        return el

    feed = ET.Element(f'{{{ns}}}feed')
    sub(feed, 'title', 'EdgeTX Lua Scripts - New Apps & Widgets')
    sub(feed, 'subtitle', 'Lua Apps and Widgets recently added to the EdgeTX Lua Scripts Gallery.')
    sub(feed, 'id', site_url)
    sub(feed, 'link', href=site_url)
    sub(feed, 'link', rel='self', type='application/atom+xml', href=site_url + 'feed.xml')
    sub(feed, 'updated', f"{dated[0]['added']}T00:00:00Z" if dated else '1970-01-01T00:00:00Z')
    author = sub(feed, 'author')
    sub(author, 'name', 'EdgeTX')

    for script in dated:
        entry = sub(feed, 'entry')
        sub(entry, 'title', script['name'])
        # Stable per entry: tag URI keyed on the date it was added and its name.
        sub(entry, 'id', f"tag:edgetx.org,{script['added']}:lua-scripts/{_slug(script['name'])}")
        sub(entry, 'link', href=script.get('infourl') or site_url)
        stamp = f"{script['added']}T00:00:00Z"
        sub(entry, 'published', stamp)
        sub(entry, 'updated', stamp)
        sub(entry, 'category', term=script.get('category', ''))
        for tag in script.get('tags') or []:
            sub(entry, 'category', term=tag)
        sub(entry, 'summary', script.get('description', ''))

        parts = [f"<p>{escape(script.get('description', ''))}</p>"]
        images = script.get('images') or []
        if images:
            src = images[0] if images[0].startswith(('http://', 'https://')) else site_url + images[0]
            parts.append(f'<p><img src="{escape(src)}" alt="{escape(script["name"])} screenshot"></p>')
        if script.get('infourl'):
            parts.append(f'<p><a href="{escape(script["infourl"])}">Project page</a> &middot; '
                         f'<a href="{escape(site_url)}?new">Gallery</a></p>')
        sub(entry, 'content', ''.join(parts), type='html')

    ET.indent(feed)
    return ET.tostring(feed, encoding='utf-8', xml_declaration=True) + b'\n'


def generate_html(scripts: list, categories: list, all_tags: list) -> str:
    """Generate the complete HTML file."""

    # Convert data to JSON strings
    def _safe_json(obj) -> str:
        return json.dumps(obj, ensure_ascii=False).replace('<', '\\u003c')

    scripts_json = _safe_json(scripts)
    categories_json = _safe_json(categories)
    all_tags_json = _safe_json(all_tags)

    # HTML template with placeholders (avoiding f-string brace conflicts)
    html_template = """<!DOCTYPE html>
<html lang="en" x-data="gallery()" :class="darkMode ? 'dark' : ''" x-cloak>
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>EdgeTX Lua Scripts Gallery</title>
    <link rel="alternate" type="application/atom+xml" title="EdgeTX Lua Scripts - New Apps &amp; Widgets" href="feed.xml">
    <script src="https://cdn.tailwindcss.com"></script>
    <script>tailwind.config = { darkMode: 'class' }</script>
    <script defer src="https://cdn.jsdelivr.net/npm/alpinejs@3.14.9/dist/cdn.min.js"></script>
    <style>
        [x-cloak] { display: none !important; }
        .edgetx-color { --edgetx: #e03c3c; }
        :root { --edgetx: #e03c3c; }
    </style>
</head>
<body class="bg-gray-100 dark:bg-gray-900 text-gray-900 dark:text-gray-100 min-h-screen edgetx-color">

    <!-- Header -->
    <header class="bg-white dark:bg-gray-800 shadow-sm sticky top-0 z-40">
        <div class="max-w-7xl mx-auto px-4 py-3 sm:px-6 lg:px-8 flex items-center justify-between gap-4">
            <div class="flex items-center gap-3">
                <h1 class="text-2xl font-bold">EdgeTX Lua Scripts</h1>
                <span class="text-sm text-gray-500 dark:text-gray-400" x-text="`(${scripts.length})`"></span>
            </div>

            <div class="flex-1 max-w-xs">
                <input
                    type="text"
                    x-model="search"
                    placeholder="Search scripts..."
                    class="w-full px-3 py-2 border border-gray-300 dark:border-gray-600 rounded-lg bg-white dark:bg-gray-700 text-gray-900 dark:text-gray-100"
                >
            </div>

            <a
                href="___REPO_URL___/issues/new?template=add-script.yml"
                target="_blank" rel="noopener noreferrer"
                class="flex items-center gap-1.5 p-2 sm:px-3 rounded-lg bg-red-600 hover:bg-red-700 text-white text-sm font-medium whitespace-nowrap transition"
                title="Add your Lua App or Widget to the gallery (opens a GitHub issue form)"
                aria-label="Submit a script"
            >
                <svg class="w-4 h-4" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24" aria-hidden="true">
                    <path stroke-linecap="round" stroke-linejoin="round" d="M12 4.5v15m7.5-7.5h-15"/>
                </svg>
                <span class="hidden sm:inline">Submit a script</span>
            </a>

            <div class="flex items-center gap-1 bg-gray-200 dark:bg-gray-700 rounded-lg p-1" role="group" aria-label="Carousel animations">
                <button
                    @click="$store.anim.toggle()"
                    class="p-1.5 rounded-md transition text-gray-500 dark:text-gray-400 hover:text-gray-900 dark:hover:text-gray-100"
                    :aria-label="$store.anim.paused ? 'Resume carousel animations' : 'Pause carousel animations'"
                    :title="$store.anim.paused ? 'Resume carousel animations' : 'Pause carousel animations'"
                    :aria-pressed="$store.anim.paused"
                >
                    <template x-if="!$store.anim.paused">
                        <svg class="w-4 h-4" fill="none" stroke="currentColor" stroke-width="1.5" viewBox="0 0 24 24">
                            <path stroke-linecap="round" stroke-linejoin="round" d="M15.75 5.25v13.5m-7.5-13.5v13.5"/>
                        </svg>
                    </template>
                    <template x-if="$store.anim.paused">
                        <svg class="w-4 h-4" fill="none" stroke="currentColor" stroke-width="1.5" viewBox="0 0 24 24">
                            <path stroke-linecap="round" stroke-linejoin="round" d="M5.25 5.653c0-.856.917-1.398 1.667-.986l11.54 6.347a1.125 1.125 0 010 1.972l-11.54 6.347a1.125 1.125 0 01-1.667-.986V5.653z"/>
                        </svg>
                    </template>
                </button>
                <button
                    @click="resetCarousels()"
                    class="p-1.5 rounded-md transition text-gray-500 dark:text-gray-400 hover:text-gray-900 dark:hover:text-gray-100"
                    aria-label="Reset carousels to first image"
                    title="Reset carousels to first image"
                >
                    <svg class="w-4 h-4" fill="none" stroke="currentColor" stroke-width="1.5" viewBox="0 0 24 24">
                        <path stroke-linecap="round" stroke-linejoin="round" d="M16.023 9.348h4.992v-.001M2.985 19.644v-4.992m0 0h4.992m-4.993 0 3.181 3.183a8.25 8.25 0 0 0 13.803-3.7M4.031 9.865a8.25 8.25 0 0 1 13.803-3.7l3.181 3.182m0-4.991v4.99"/>
                    </svg>
                </button>
            </div>

            <div class="flex items-center gap-1 bg-gray-200 dark:bg-gray-700 rounded-lg p-1" role="group" aria-label="Theme">
                <button
                    @click="setTheme('light')"
                    :class="theme === 'light' ? 'bg-white dark:bg-gray-900 text-red-600 shadow-sm' : 'text-gray-500 dark:text-gray-400 hover:text-gray-900 dark:hover:text-gray-100'"
                    class="p-1.5 rounded-md transition"
                    aria-label="Light theme"
                    :aria-pressed="theme === 'light'"
                >
                    <svg class="w-4 h-4" fill="none" stroke="currentColor" stroke-width="1.5" viewBox="0 0 24 24">
                        <path stroke-linecap="round" stroke-linejoin="round" d="M12 3v2.25m6.364.386-1.591 1.591M21 12h-2.25m-.386 6.364-1.591-1.591M12 18.75V21m-4.773-4.227-1.591 1.591M5.25 12H3m4.227-4.773L5.636 5.636M15.75 12a3.75 3.75 0 1 1-7.5 0 3.75 3.75 0 0 1 7.5 0Z"/>
                    </svg>
                </button>
                <button
                    @click="setTheme('system')"
                    :class="theme === 'system' ? 'bg-white dark:bg-gray-900 text-red-600 shadow-sm' : 'text-gray-500 dark:text-gray-400 hover:text-gray-900 dark:hover:text-gray-100'"
                    class="p-1.5 rounded-md transition"
                    aria-label="Use system theme"
                    :aria-pressed="theme === 'system'"
                >
                    <svg class="w-4 h-4" fill="none" stroke="currentColor" stroke-width="1.5" viewBox="0 0 24 24">
                        <path stroke-linecap="round" stroke-linejoin="round" d="M9 17.25v1.007a3 3 0 0 1-.879 2.122L7.5 21h9l-.621-.621A3 3 0 0 1 15 18.257V17.25m6-12V15a2.25 2.25 0 0 1-2.25 2.25H5.25A2.25 2.25 0 0 1 3 15V5.25m18 0A2.25 2.25 0 0 0 18.75 3H5.25A2.25 2.25 0 0 0 3 5.25m18 0V12a2.25 2.25 0 0 1-2.25 2.25H5.25A2.25 2.25 0 0 1 3 12V5.25"/>
                    </svg>
                </button>
                <button
                    @click="setTheme('dark')"
                    :class="theme === 'dark' ? 'bg-white dark:bg-gray-900 text-red-600 shadow-sm' : 'text-gray-500 dark:text-gray-400 hover:text-gray-900 dark:hover:text-gray-100'"
                    class="p-1.5 rounded-md transition"
                    aria-label="Dark theme"
                    :aria-pressed="theme === 'dark'"
                >
                    <svg class="w-4 h-4" fill="none" stroke="currentColor" stroke-width="1.5" viewBox="0 0 24 24">
                        <path stroke-linecap="round" stroke-linejoin="round" d="M21.752 15.002A9.72 9.72 0 0 1 18 15.75c-5.385 0-9.75-4.365-9.75-9.75 0-1.33.266-2.597.748-3.752A9.753 9.753 0 0 0 3 11.25C3 16.635 7.365 21 12.75 21a9.753 9.753 0 0 0 9.002-5.998Z"/>
                    </svg>
                </button>
            </div>
        </div>
    </header>

    <!-- Filters Bar -->
    <div class="sticky top-[57px] z-30 bg-white dark:bg-gray-800 border-b border-gray-200 dark:border-gray-700 shadow-sm">
        <div class="max-w-7xl mx-auto px-4 py-4 sm:px-6 lg:px-8">
            <!-- Category Tabs (horizontally scrollable) -->
            <div class="mb-4">
                <div class="flex gap-2 overflow-x-auto pb-2">
                    <button
                        @click="activeCategory = null"
                        :class="activeCategory === null ? 'bg-red-600 text-white' : 'bg-gray-200 dark:bg-gray-700 text-gray-900 dark:text-gray-100 hover:bg-gray-300 dark:hover:bg-gray-600'"
                        class="px-4 py-2 rounded-full whitespace-nowrap font-medium transition text-sm"
                    >
                        All
                    </button>
                    <template x-for="cat in categories" :key="cat">
                        <button
                            @click="activeCategory = activeCategory === cat ? null : cat"
                            :class="activeCategory === cat ? 'bg-red-600 text-white' : 'bg-gray-200 dark:bg-gray-700 text-gray-900 dark:text-gray-100 hover:bg-gray-300 dark:hover:bg-gray-600'"
                            class="px-4 py-2 rounded-full whitespace-nowrap font-medium transition text-sm"
                            x-text="cat"
                        ></button>
                    </template>
                </div>
            </div>

            <!-- Tag Chips (wrapping) -->
            <div class="flex flex-wrap gap-2">
                <template x-if="newCount > 0">
                    <button
                        @click="newOnly = !newOnly"
                        :class="newOnly ? 'bg-green-100 dark:bg-green-900/40 text-green-800 dark:text-green-300 border-green-600' : 'bg-gray-100 dark:bg-gray-700 text-gray-700 dark:text-gray-300 border-gray-300 dark:border-gray-600 hover:border-green-600'"
                        class="px-3 py-1 rounded-full text-xs font-semibold border transition cursor-pointer"
                        :aria-pressed="newOnly"
                        :title="`Only show scripts added in the last ${NEW_DAYS} days`"
                        x-text="`New (${newCount})`"
                    ></button>
                </template>
                <template x-for="tag in allTags" :key="tag">
                    <button
                        @click="toggleTag(tag)"
                        :class="activeTags.includes(tag) ? 'bg-red-100 dark:bg-red-900/40 text-red-700 dark:text-red-300 border-red-600' : 'bg-gray-100 dark:bg-gray-700 text-gray-700 dark:text-gray-300 border-gray-300 dark:border-gray-600 hover:border-red-600'"
                        class="px-3 py-1 rounded-full text-xs font-medium border transition cursor-pointer"
                        x-text="tag"
                    ></button>
                </template>
            </div>
        </div>
    </div>

    <!-- Results Count + Sort -->
    <div class="max-w-7xl mx-auto px-4 py-3 sm:px-6 lg:px-8 text-sm text-gray-600 dark:text-gray-400 flex items-center justify-between gap-4">
        <span x-text="`${filtered.length} script${filtered.length !== 1 ? 's' : ''} found`"></span>
        <div class="flex items-center gap-4">
        <a href="feed.xml" class="flex items-center gap-1 hover:text-red-600 dark:hover:text-red-400" title="Atom feed of newly added scripts">
            <svg class="w-4 h-4" fill="none" stroke="currentColor" stroke-width="1.5" viewBox="0 0 24 24" aria-hidden="true">
                <path stroke-linecap="round" stroke-linejoin="round" d="M12.75 19.5v-.75a7.5 7.5 0 0 0-7.5-7.5H4.5m0-6.75h.75c7.87 0 14.25 6.38 14.25 14.25v.75M6 18.75a.75.75 0 1 1-1.5 0 .75.75 0 0 1 1.5 0Z"/>
            </svg>
            <span>Feed</span>
        </a>
        <label class="flex items-center gap-2">
            <span>Sort by</span>
            <select
                x-model="sort"
                class="px-2 py-1 border border-gray-300 dark:border-gray-600 rounded-lg bg-white dark:bg-gray-700 text-gray-900 dark:text-gray-100"
            >
                <option value="name">Name (A&ndash;Z)</option>
                <option value="added">Newest</option>
                <option value="updated">Recently updated</option>
            </select>
        </label>
        </div>
    </div>

    <!-- Gallery Grid -->
    <main class="max-w-7xl mx-auto px-4 py-8 sm:px-6 lg:px-8">
        <div class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-6">
            <template x-for="(script, si) in filtered" :key="script.name">
                <div x-data="card(script, si)" class="bg-white dark:bg-gray-800 rounded-xl shadow-sm hover:shadow-md transition flex flex-col overflow-hidden">

                    <!-- Image Carousel -->
                    <div
                        class="relative bg-gray-900 aspect-video overflow-hidden"
                        @mouseenter="pauseAuto()"
                        @mouseleave="resumeAuto()"
                    >
                        <template x-if="script.images.length === 0">
                            <div class="w-full h-full flex flex-col items-center justify-center gap-2">
                                <svg class="w-12 h-12 text-gray-600" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                    <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 16l4.586-4.586a2 2 0 012.828 0L16 16m-2-2l1.586-1.586a2 2 0 012.828 0L20 14m-6-6h.01M6 20h12a2 2 0 002-2V6a2 2 0 00-2-2H6a2 2 0 00-2 2v12a2 2 0 002 2z"/>
                                </svg>
                                <span class="text-gray-500 text-sm">No screenshot</span>
                            </div>
                        </template>

                        <template x-if="script.images.length > 0">
                            <div>
                                <!-- Current Image -->
                                <img
                                    :src="script.images[currentIndex]"
                                    :alt="`${script.name} screenshot ${currentIndex + 1}`"
                                    class="w-full h-full object-cover cursor-pointer"
                                    @click="window.dispatchEvent(new CustomEvent('open-lightbox', { detail: { script, index: currentIndex } }))"
                                >

                                <!-- Prev/Next Arrows (only if multiple images) -->
                                <template x-if="script.images.length > 1">
                                    <div class="contents">
                                        <button
                                            @click="prev()"
                                            class="absolute left-2 top-1/2 -translate-y-1/2 bg-black/50 hover:bg-black/70 text-white p-2 rounded-full transition"
                                            aria-label="Previous image"
                                        >
                                            <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 19l-7-7 7-7"/>
                                            </svg>
                                        </button>
                                        <button
                                            @click="next()"
                                            class="absolute right-2 top-1/2 -translate-y-1/2 bg-black/50 hover:bg-black/70 text-white p-2 rounded-full transition"
                                            aria-label="Next image"
                                        >
                                            <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 5l7 7-7 7"/>
                                            </svg>
                                        </button>

                                        <!-- Dot Indicators -->
                                        <div class="absolute bottom-2 left-1/2 -translate-x-1/2 flex gap-1">
                                            <template x-for="(_, i) in script.images" :key="i">
                                                <button
                                                    @click="goTo(i)"
                                                    :class="currentIndex === i ? 'bg-white' : 'bg-white/50'"
                                                    class="w-2 h-2 rounded-full transition"
                                                    :aria-label="`Go to image ${i + 1}`"
                                                ></button>
                                            </template>
                                        </div>
                                    </div>
                                </template>
                            </div>
                        </template>
                    </div>

                    <!-- Card Body -->
                    <div class="p-4 flex flex-col gap-2 flex-1">
                        <h3 class="font-bold text-lg">
                            <template x-if="script.infourl">
                                <a :href="script.infourl" target="_blank" rel="noopener noreferrer" class="text-red-600 dark:text-red-400 hover:underline flex items-center gap-1">
                                    <span x-text="script.name"></span>
                                    <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M10 6H6a2 2 0 00-2 2v10a2 2 0 002 2h10a2 2 0 002-2v-4m-4-6l6 6m0 0l-6 6m6-6H9"/>
                                    </svg>
                                </a>
                            </template>
                            <template x-if="!script.infourl">
                                <span x-text="script.name"></span>
                            </template>
                        </h3>

                        <div class="flex flex-wrap items-center gap-1">
                            <span class="inline-flex w-fit px-2 py-0.5 rounded-full text-xs font-medium bg-red-100 dark:bg-red-900/40 text-red-700 dark:text-red-300">
                                <span x-text="script.category"></span>
                            </span>
                            <template x-if="isNew(script)">
                                <span
                                    class="inline-flex w-fit px-2 py-0.5 rounded-full text-xs font-semibold bg-green-100 dark:bg-green-900/40 text-green-800 dark:text-green-300"
                                    :title="`Added ${script.added}`"
                                >New</span>
                            </template>
                            <template x-if="isRecentlyUpdated(script)">
                                <span
                                    class="inline-flex w-fit px-2 py-0.5 rounded-full text-xs font-semibold bg-blue-100 dark:bg-blue-900/40 text-blue-800 dark:text-blue-300"
                                    :title="`Updated ${script.updated}`"
                                >Updated</span>
                            </template>
                        </div>

                        <p class="text-sm text-gray-600 dark:text-gray-300 flex-1">
                            <span x-text="script.description"></span>
                        </p>

                        <div class="flex flex-wrap gap-1">
                            <template x-for="tag in (Array.isArray(script.tags) ? script.tags : [])" :key="tag">
                                <button
                                    @click="window.dispatchEvent(new CustomEvent('filter-tag', { detail: { tag } }))"
                                    class="px-2 py-1 text-xs rounded border border-gray-300 dark:border-gray-600 bg-gray-50 dark:bg-gray-700 hover:bg-gray-100 dark:hover:bg-gray-600 text-gray-700 dark:text-gray-300 transition cursor-pointer"
                                    x-text="tag"
                                ></button>
                            </template>
                        </div>

                        <a
                            :href="updateUrl(script)"
                            target="_blank" rel="noopener noreferrer"
                            class="self-end text-xs text-gray-500 dark:text-gray-400 hover:text-red-600 dark:hover:text-red-400 hover:underline"
                            title="Report a broken link or suggest changes to this entry (opens a GitHub issue form)"
                        >Suggest an edit</a>
                    </div>
                </div>
            </template>
        </div>

        <!-- Empty State -->
        <template x-if="filtered.length === 0">
            <div class="text-center py-12">
                <svg class="w-16 h-16 text-gray-400 mx-auto mb-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                    <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9.172 16.172a4 4 0 015.656 0M9 10h.01M15 10h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z"/>
                </svg>
                <p class="text-lg text-gray-600 dark:text-gray-400">No scripts match your filters.</p>
                <p class="mt-2 text-sm text-gray-500 dark:text-gray-400">
                    Know one that should be here?
                    <a href="___REPO_URL___/issues/new?template=add-script.yml" target="_blank" rel="noopener noreferrer" class="text-red-600 dark:text-red-400 hover:underline">Submit it to the gallery</a>.
                </p>
            </div>
        </template>
    </main>

    <!-- Footer -->
    <footer class="border-t border-gray-200 dark:border-gray-700 mt-8">
        <div class="max-w-7xl mx-auto px-4 py-6 sm:px-6 lg:px-8 text-sm text-gray-600 dark:text-gray-400 flex flex-col sm:flex-row gap-3 sm:items-center sm:justify-between">
            <p>Scripts are made by the community and hosted by their authors; this gallery links to them.</p>
            <nav class="flex flex-wrap gap-x-4 gap-y-1" aria-label="Contribute">
                <a href="___REPO_URL___/issues/new?template=add-script.yml" target="_blank" rel="noopener noreferrer" class="hover:text-red-600 dark:hover:text-red-400 hover:underline">Submit a script</a>
                <a href="___REPO_URL___/issues/new?template=update-script.yml" target="_blank" rel="noopener noreferrer" class="hover:text-red-600 dark:hover:text-red-400 hover:underline">Update an entry</a>
                <a href="___REPO_URL___/issues/new?template=feedback.yml" target="_blank" rel="noopener noreferrer" class="hover:text-red-600 dark:hover:text-red-400 hover:underline">Feedback</a>
                <a href="feed.xml" class="hover:text-red-600 dark:hover:text-red-400 hover:underline">Feed</a>
                <a href="___REPO_URL___" target="_blank" rel="noopener noreferrer" class="hover:text-red-600 dark:hover:text-red-400 hover:underline">GitHub</a>
            </nav>
        </div>
    </footer>

    <!-- Lightbox Modal -->
    <div
        x-data="lightbox()"
        @window:open-lightbox="openWith($event.detail)"
        x-show="open"
        class="fixed inset-0 bg-black/90 z-50 flex items-center justify-center p-4"
        @keydown.window.escape="close()"
        @keydown.window.left="prev()"
        @keydown.window.right="next()"
    >
        <template x-if="open">
            <div class="relative w-full h-full flex flex-col items-center justify-center max-w-4xl">
                <!-- Image -->
                <img
                    :src="images[index]"
                    :alt="`${scriptName} screenshot ${index + 1}`"
                    class="max-w-full max-h-[85vh] object-contain"
                >

                <!-- Image Counter -->
                <div class="absolute top-4 right-4 bg-black/50 text-white px-3 py-1 rounded-full text-sm">
                    <span x-text="`${index + 1} / ${images.length}`"></span>
                </div>

                <!-- Close Button -->
                <button
                    @click="close()"
                    class="absolute top-4 left-4 bg-black/50 hover:bg-black/70 text-white p-2 rounded-full transition"
                    aria-label="Close lightbox"
                >
                    <svg class="w-6 h-6" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12"/>
                    </svg>
                </button>

                <!-- Prev/Next Buttons -->
                <template x-if="images.length > 1">
                    <div class="contents">
                        <button
                            @click="prev()"
                            class="absolute left-4 top-1/2 -translate-y-1/2 bg-black/50 hover:bg-black/70 text-white p-3 rounded-full transition"
                            aria-label="Previous image"
                        >
                            <svg class="w-6 h-6" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 19l-7-7 7-7"/>
                            </svg>
                        </button>
                        <button
                            @click="next()"
                            class="absolute right-4 top-1/2 -translate-y-1/2 bg-black/50 hover:bg-black/70 text-white p-3 rounded-full transition"
                            aria-label="Next image"
                        >
                            <svg class="w-6 h-6" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 5l7 7-7 7"/>
                            </svg>
                        </button>
                    </div>

                    <!-- Dot Indicators -->
                    <div class="absolute bottom-4 left-1/2 -translate-x-1/2 flex gap-2">
                        <template x-for="(_, i) in images" :key="i">
                            <button
                                @click="index = i"
                                :class="index === i ? 'bg-white' : 'bg-white/50'"
                                class="w-3 h-3 rounded-full transition"
                                :aria-label="`Go to image ${i + 1}`"
                            ></button>
                        </template>
                    </div>
                </template>
            </div>
        </template>
    </div>

    <!-- JavaScript -->
    <script>
        const SCRIPTS = ___SCRIPTS_JSON___;
        const CATEGORIES = ___CATEGORIES_JSON___;
        const ALL_TAGS = ___ALL_TAGS_JSON___;
        const NEW_DAYS = ___NEW_DAYS___;
        const REPO_URL = '___REPO_URL___';

        // Update form for an entry, with App Name (field id "name") and the
        // issue title prefilled so the maintainer can match it to scripts.json.
        function updateUrl(script) {
            const params = new URLSearchParams({
                template: 'update-script.yml',
                title: `[Lua App Update] ${script.name}`,
                name: script.name,
            });
            return `${REPO_URL}/issues/new?${params}`;
        }

        // Days since a YYYY-MM-DD date (UTC midnight); Infinity when absent.
        function daysSince(dateStr) {
            if (!dateStr) return Infinity;
            const t = Date.parse(`${dateStr}T00:00:00Z`);
            return Number.isNaN(t) ? Infinity : (Date.now() - t) / 86400000;
        }

        function isNew(script) {
            return daysSince(script.added) <= NEW_DAYS;
        }

        // "Updated" only shows when "New" doesn't, so a card never has both.
        function isRecentlyUpdated(script) {
            return !isNew(script) && daysSince(script.updated) <= NEW_DAYS;
        }

        const byName = (a, b) => a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: 'base' });

        // Dates are YYYY-MM-DD, so string order is date order. Undated
        // entries ('') sort last; ties fall back to name.
        const SORTS = {
            name: byName,
            added: (a, b) => (b.added || '').localeCompare(a.added || '') || byName(a, b),
            updated: (a, b) => (b.updated || b.added || '').localeCompare(a.updated || a.added || '') || byName(a, b),
        };

        document.addEventListener('alpine:init', () => {
            const prefersReduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
            const storedAnim = localStorage.getItem('anim-paused');
            Alpine.store('anim', {
                paused: storedAnim !== null ? storedAnim === 'true' : prefersReduced,
                toggle() {
                    this.paused = !this.paused;
                    localStorage.setItem('anim-paused', this.paused);
                }
            });
        });

        function resetCarousels() {
            window.dispatchEvent(new CustomEvent('reset-carousels'));
        }

        function gallery() {
            return {
                scripts: SCRIPTS,
                categories: CATEGORIES,
                allTags: ALL_TAGS,
                search: '',
                activeCategory: null,
                activeTags: [],
                // ?new in the URL (e.g. linked from the feed) opens the New filter
                newOnly: new URLSearchParams(window.location.search).has('new'),
                sort:SORTS[localStorage.getItem('sort')] ? localStorage.getItem('sort') : 'name',
                theme: localStorage.getItem('theme') || 'system',
                osDark: window.matchMedia('(prefers-color-scheme: dark)').matches,

                get darkMode() {
                    return this.theme === 'system' ? this.osDark : this.theme === 'dark';
                },

                setTheme(t) {
                    this.theme = t;
                    if (t === 'system') {
                        localStorage.removeItem('theme');
                    } else {
                        localStorage.setItem('theme', t);
                    }
                },

                get newCount() {
                    return this.scripts.filter(isNew).length;
                },

                get filtered() {
                    return this.scripts.filter(script => {
                        if (this.newOnly && !isNew(script)) {
                            return false;
                        }

                        // Filter by category
                        if (this.activeCategory !== null && script.category !== this.activeCategory) {
                            return false;
                        }

                        // Filter by tags (AND — must have all active tags)
                        if (this.activeTags.length > 0) {
                            const scriptTags = script.tags || [];
                            const hasAllTags = this.activeTags.every(tag => scriptTags.includes(tag));
                            if (!hasAllTags) {
                                return false;
                            }
                        }

                        // Filter by search (case-insensitive, name or description)
                        if (this.search.trim() !== '') {
                            const searchLower = this.search.toLowerCase();
                            const matchesName = (script.name || '').toLowerCase().includes(searchLower);
                            const matchesDesc = (script.description || '').toLowerCase().includes(searchLower);
                            if (!matchesName && !matchesDesc) {
                                return false;
                            }
                        }

                        return true;
                    }).sort(SORTS[this.sort] || byName);
                },

                toggleTag(tag) {
                    const index = this.activeTags.indexOf(tag);
                    if (index > -1) {
                        this.activeTags.splice(index, 1);
                    } else {
                        this.activeTags.push(tag);
                    }
                },

                init() {
                    // Follow OS theme changes live while no explicit choice overrides it
                    window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', (e) => {
                        this.osDark = e.matches;
                    });

                    this.$watch('sort', (value) => {
                        if (value === 'name') {
                            localStorage.removeItem('sort');
                        } else {
                            localStorage.setItem('sort', value);
                        }
                    });

                    // Listen for filter-tag events from tag chips
                    window.addEventListener('filter-tag', (e) => {
                        this.toggleTag(e.detail.tag);
                    });
                }
            };
        }

        function card(script, si) {
            return {
                script,
                currentIndex: 0,
                timer: null,

                init() {
                    if (script.images.length > 1 && !Alpine.store('anim').paused) {
                        this.startAuto();
                    }

                    this.$watch(() => Alpine.store('anim').paused, (paused) => {
                        if (paused) {
                            this.pauseAuto();
                        } else {
                            this.resumeAuto();
                        }
                    });

                    this._resetHandler = () => {
                        this.currentIndex = 0;
                        this.pauseAuto();
                        this.resumeAuto();
                    };
                    window.addEventListener('reset-carousels', this._resetHandler);
                },

                destroy() {
                    this.pauseAuto();
                    window.removeEventListener('reset-carousels', this._resetHandler);
                },

                startAuto() {
                    this.pauseAuto();
                    this.timer = setInterval(() => {
                        this.next();
                    }, 4000 + si * 200);
                },

                pauseAuto() {
                    if (this.timer) {
                        clearInterval(this.timer);
                        this.timer = null;
                    }
                },

                resumeAuto() {
                    if (this.script.images.length > 1 && this.timer === null && !Alpine.store('anim').paused) {
                        this.startAuto();
                    }
                },

                prev() {
                    this.currentIndex = (this.currentIndex - 1 + this.script.images.length) % this.script.images.length;
                },

                next() {
                    this.currentIndex = (this.currentIndex + 1) % this.script.images.length;
                },

                goTo(i) {
                    this.currentIndex = i;
                    this.pauseAuto();
                    this.resumeAuto();
                }
            };
        }

        function lightbox() {
            return {
                open: false,
                images: [],
                index: 0,
                scriptName: '',

                openWith(data) {
                    this.images = data.script.images;
                    this.scriptName = data.script.name;
                    this.index = data.index;
                    this.open = true;
                },

                close() {
                    this.open = false;
                },

                prev() {
                    this.index = (this.index - 1 + this.images.length) % this.images.length;
                },

                next() {
                    this.index = (this.index + 1) % this.images.length;
                }
            };
        }
    </script>
</body>
</html>"""

    # Replace placeholders with actual JSON
    html_output = html_template.replace('___SCRIPTS_JSON___', scripts_json)
    html_output = html_output.replace('___CATEGORIES_JSON___', categories_json)
    html_output = html_output.replace('___ALL_TAGS_JSON___', all_tags_json)
    html_output = html_output.replace('___NEW_DAYS___', str(NEW_DAYS))
    html_output = html_output.replace('___REPO_URL___', REPO_URL)

    return html_output


def main():
    parser = argparse.ArgumentParser(
        description='Generate a static gallery website for EdgeTX Lua scripts.'
    )
    parser.add_argument(
        '--scripts-json',
        type=Path,
        default=Path('scripts.json'),
        help='Path to scripts.json (default: scripts.json)'
    )
    parser.add_argument(
        '--assets-dir',
        type=Path,
        default=Path('ASSETS'),
        help='Path to assets directory (default: ASSETS)'
    )
    parser.add_argument(
        '--output-dir',
        type=Path,
        default=Path('site'),
        help='Output directory for generated site (default: site)'
    )
    parser.add_argument(
        '--site-url',
        default=DEFAULT_SITE_URL,
        help=f'Public URL the site is served from, for absolute links in feed.xml (default: {DEFAULT_SITE_URL})'
    )

    args = parser.parse_args()

    # Resolve paths relative to CWD
    scripts_json_path = args.scripts_json.resolve()
    assets_dir = args.assets_dir.resolve()
    output_dir = args.output_dir.resolve()

    # Create output directory
    output_dir.mkdir(parents=True, exist_ok=True)

    # Load scripts
    scripts = load_scripts(scripts_json_path)

    # Process images
    process_images(scripts, assets_dir, output_dir)

    # Extract categories and tags
    categories = get_categories(scripts)
    all_tags = get_all_tags(scripts)

    # Generate HTML
    html_content = generate_html(scripts, categories, all_tags)

    # Write index.html
    index_path = output_dir / 'index.html'
    with open(index_path, 'w', encoding='utf-8') as f:
        f.write(html_content)

    # Write feed.xml
    (output_dir / 'feed.xml').write_bytes(generate_feed(scripts, args.site_url))

    print(f"Site generated in {output_dir}/")


if __name__ == '__main__':
    main()
