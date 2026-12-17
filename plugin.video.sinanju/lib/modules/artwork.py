# -*- coding: utf-8 -*-
# Custom artwork overrides.
#
# Concept and artwork types adapted from TMDb Helper (plugin.video.themoviedb.helper, jurialmunkey, GPL-3.0-or-later):
# lib/script/method/modify_artwork.py and the user_art tables. Sinanju stores the choices in its own artwork.db and
# applies them while a listing is built, so nothing here depends on TMDb Helper or on any skin.
#
# One resolution rule, effective_art(), serves the picker and every listing. Most specific source first:
#   own override at the scope > hard parent override > the item's own (distinct) provider art > fallback parent override > base art
# "distinct" is art the item really has (a season's TMDb poster, an episode's still, Simkl season art) and is stated by the
# listing builder, never guessed from URLs. Hard parents replace it, fallback parents only fill in when there is none.
#   movie / show .. own override > provider art. thumb, when not overridden, is poster or landscape or fanart as the builders did
#   season ........ poster, fanart, landscape, clearlogo : season override > season's own art > show override > show art
#   episode ....... poster : episode override > anthology poster > show override > show poster
#                   fanart, clearlogo : episode > season override (hard) > season-specific art > show override > show art
#                   thumb, landscape : episode override > the episode's own still > season landscape > season thumb > show landscape
#                                      Spoilers avoided and unwatched: the still is masked, so the episode override is not shown either.
#                   season.poster : season override > the season's own poster > show override
#                   tvshow.* ..... show override > show art
# TMDb Helper inherits user art down episode > season > show for every type and replaces child art; Sinanju keeps the
# order but lets distinct child art win over inherited choices, to preserve existing behavior.
# Overrides are read from artwork.db only. They are never written into a metadata cache or a cached row packet,
# so cache refreshes cannot lose them and a change shows on the next listing build.
import hashlib
import os
import re
import tempfile
import time
from urllib.parse import urlsplit
from caches.artwork_cache import artwork_cache, read_backup
# from modules.kodi_utils import logger

ART_TYPES = ('poster', 'fanart', 'landscape', 'clearlogo', 'thumb')
ART_LABELS = {'poster': 'Poster', 'fanart': 'Fanart', 'landscape': 'Landscape', 'clearlogo': 'Clearlogo', 'thumb': 'Thumbnail'}
NOT_SET = -1
REVISION_PROP = 'sinanju.artwork_revision'
RETRY_SECONDS = 2.0
MANAGED_DIR = 'images/artwork'
IMAGE_EXTENSIONS = ('.jpg', '.jpeg', '.png', '.gif', '.bmp', '.tif', '.tiff', '.webp')
MAX_LOCAL_BYTES = 25 * 1024 * 1024
_ID_EMPTY = (None, '', 'None', 'empty_setting', 0, '0', '0000000')
_URL_SCHEMES = ('http', 'https', 'special', 'smb', 'nfs', 'ftp', 'ftps', 'sftp', 'dav', 'davs', 'upnp', 'image', 'file')
_HOST_SCHEMES = ('http', 'https', 'smb', 'nfs', 'ftp', 'ftps', 'sftp', 'dav', 'davs', 'upnp')
_MANAGED_NAME = re.compile(r'^[0-9a-f]{24}\.(?:jpg|jpeg|png|gif|bmp|tif|tiff|webp)$')
_TMDB_IMAGE = 'https://image.tmdb.org/t/p/%s%s'
_TMDB_SIZES = {'poster': 'w780', 'fanart': 'w1280', 'landscape': 'w1280', 'thumb': 'w1280', 'clearlogo': 'original'}
_TMDB_PREVIEW = {'poster': 'w342', 'fanart': 'w500', 'landscape': 'w500', 'thumb': 'w500', 'clearlogo': 'w342'}

# ---------------------------------------------------------------------------------------------------------------
# Identity and addresses
# ---------------------------------------------------------------------------------------------------------------

def make_identity(media_type, tmdb_id, season=None, episode=None):
	"""(media_type, tmdb_id, season, episode) or None. media_type is 'movie' or 'tvshow'; season/episode are NOT_SET when unused.
	Movies and shows are separate namespaces, so a movie and a show sharing a TMDb id never collide."""
	if media_type in ('movie', 'movies'): media_type = 'movie'
	elif media_type in ('tvshow', 'tv', 'season', 'episode'): media_type = 'tvshow'
	else: return None
	try:
		if isinstance(tmdb_id, bool) or tmdb_id in _ID_EMPTY or int(tmdb_id) <= 0: return None
		tmdb_id = str(int(tmdb_id))
		season = NOT_SET if season in (None, '', 'None') else int(season)
		episode = NOT_SET if episode in (None, '', 'None') else int(episode)
	except (TypeError, ValueError): return None
	if media_type == 'movie': season = episode = NOT_SET
	elif season < NOT_SET or episode < NOT_SET or (season == NOT_SET and episode != NOT_SET): return None
	return media_type, tmdb_id, season, episode

def valid_art_url(url):
	"""Web (http/https), Kodi virtual filesystem (special://, smb://, nfs://, ...) or an absolute local path. Network schemes need a
	host and a valid port. Unknown schemes, control characters (including NUL), blanks inside web addresses and over-long values are refused."""
	if not url or not isinstance(url, str) or len(url) > 2048: return False
	if url != url.strip() or any(ord(i) < 32 or ord(i) == 127 for i in url): return False
	if '://' in url:
		scheme, rest = url.split('://', 1)
		scheme = scheme.lower()
		if scheme not in _URL_SCHEMES or not rest.strip('/'): return False
		if scheme in ('http', 'https') and any(i.isspace() for i in url): return False
		try:
			parts = urlsplit(url)
			parts.port  # raises ValueError for a malformed or out-of-range port
			return bool(parts.hostname) if scheme in _HOST_SCHEMES else True
		except ValueError: return False
	return url.startswith('/') or (len(url) > 2 and url[0].isalpha() and url[1] == ':' and url[2] in '\\/')

# ---------------------------------------------------------------------------------------------------------------
# Managed copies of local images: immutable, named by content, kept in the profile so settings backups carry them
# ---------------------------------------------------------------------------------------------------------------

def _managed_prefix():
	from modules import kodi_utils
	return 'special://profile/addon_data/%s/%s/' % (kodi_utils.OFFICIAL_ADDON_ID, MANAGED_DIR)

def managed_name(url):
	"""The file name when url refers to a managed image, None when it does not, False when it claims to but the name is not valid."""
	prefix = _managed_prefix()
	if not isinstance(url, str) or not url.startswith(prefix): return None
	name = url[len(prefix):]
	return name if _MANAGED_NAME.match(name) else False

def looks_like_image(path):
	"""Content check (not the extension): JPEG, PNG, GIF, BMP, WebP or TIFF signature, and a sane size."""
	try:
		size = os.path.getsize(path)
		if size <= 16 or size > MAX_LOCAL_BYTES: return False
		with open(path, 'rb') as handle: head = handle.read(12)
	except OSError: return False
	return (head.startswith((b'\xff\xd8\xff', b'\x89PNG\r\n\x1a\n', b'GIF87a', b'GIF89a', b'BM', b'II*\x00', b'MM\x00*'))
			or (head[:4] == b'RIFF' and head[8:12] == b'WEBP'))

def _digest(path):
	digest = hashlib.sha1()
	with open(path, 'rb') as handle:
		for chunk in iter(lambda: handle.read(65536), b''): digest.update(chunk)
	return digest.hexdigest()[:24]

def managed_dir():
	"""The real managed folder, created if needed. Refuses a folder that is, or sits behind, a link."""
	from modules import kodi_utils
	profile = os.path.realpath(kodi_utils.translate_path(kodi_utils.addon_profile()))
	folder = os.path.join(profile, *MANAGED_DIR.split('/'))
	for part in (os.path.dirname(folder), folder):
		if os.path.islink(part): raise OSError('the managed artwork folder is a link')
	os.makedirs(folder, exist_ok=True)
	if os.path.realpath(folder) != folder: raise OSError('the managed artwork folder is outside the profile')
	return folder

def store_managed(source, name=None):
	"""Copies a verified image into the managed folder under its content name (written to a temporary file, then renamed) and
	returns the name. Raises ValueError for something that is not an image, or whose content does not match name, and OSError
	when it cannot be stored. An existing identical copy is reused. The source is never changed."""
	if not looks_like_image(source): raise ValueError('not a usable image file')
	digest = _digest(source)
	extension = os.path.splitext(source)[1].lower() if name is None else os.path.splitext(name)[1]
	computed = digest + extension
	if name is not None and name != computed: raise ValueError('image content does not match its name')
	if not _MANAGED_NAME.match(computed): raise ValueError('unsupported image type')
	folder = managed_dir()
	target = os.path.join(folder, computed)
	if os.path.isfile(target) and not os.path.islink(target) and _digest(target) == digest: return computed
	handle, partial = tempfile.mkstemp(dir=folder, prefix='.', suffix='.part')
	try:
		with os.fdopen(handle, 'wb') as out, open(source, 'rb') as src:
			for chunk in iter(lambda: src.read(65536), b''): out.write(chunk)
		if _digest(partial) != digest: raise OSError('copy did not match the source')
		os.replace(partial, target)
	finally:
		if os.path.exists(partial): os.remove(partial)
	return computed

def import_local_file(path):
	"""A locally chosen image becomes a managed copy (so Export Settings carries it) and its managed address is returned. Network and
	other virtual-filesystem paths (smb://, nfs://, ...) are kept as they are and work only where they are reachable. None means the
	file is not a usable local image. The original is never moved or deleted."""
	try:
		from modules import kodi_utils
		source = kodi_utils.translate_path(path)
		if '://' in source: return path
		return _managed_prefix() + store_managed(source)
	except (OSError, ValueError): return None

# ---------------------------------------------------------------------------------------------------------------
# Storage access
# ---------------------------------------------------------------------------------------------------------------

def valid_row(row):
	"""Whether a stored or imported (media_type, tmdb_id, season, episode, art_type, url) row is usable. Never raises."""
	try:
		media_type, tmdb_id, season, episode, art_type, url = row
		if not all(isinstance(i, str) for i in (media_type, tmdb_id, art_type, url)): return False
		if any(isinstance(i, (bool, float)) or not isinstance(i, int) for i in (season, episode)): return False
		identity = make_identity(media_type, tmdb_id, season, episode)
		return bool(identity) and identity == (media_type, tmdb_id, season, episode) and art_type in ART_TYPES and valid_art_url(url) and managed_name(url) is not False
	except Exception: return False

def restore_backup(staged_path, images_root):
	"""All-or-nothing restore of a backup's artwork choices. Every row must be valid and every managed image it refers to must be
	present (in images_root/artwork) and verified before anything changes; the images are installed first and the choices are replaced
	in one transaction last. Any failure raises ValueError / OSError and leaves the current choices and their files as they were.
	Returns the number of choices installed."""
	rows = read_backup(staged_path)
	bad = sum(1 for i in rows if not valid_row(i))
	if bad: raise ValueError('%s of %s choices are malformed' % (bad, len(rows)))
	for name in sorted({managed_name(i[5]) for i in rows} - {None}):
		source = os.path.join(images_root, 'artwork', name)
		if os.path.isfile(source) and not os.path.islink(source): store_managed(source, name)
		else:
			existing = os.path.join(managed_dir(), name)
			if not (looks_like_image(existing) and not os.path.islink(existing) and _digest(existing) == name.split('.')[0]):
				raise ValueError('the backup is missing an image its choices use (%s)' % name)
	if not artwork_cache.replace_all(rows): raise OSError('could not install the choices')
	_bump_revision()
	return len(rows)

class ArtworkOverrides:
	"""Overrides stored for one title: {(season, episode): {art_type: url}}. Falsy when empty."""
	def __init__(self, rows=()):
		self.data = {}
		for season, episode, art_type, url in rows or (): self.data.setdefault((season, episode), {})[art_type] = url

	def __bool__(self):
		return bool(self.data)

	def exact(self, season=None, episode=None):
		"""Overrides stored at exactly this scope (no inheritance)."""
		try: key = (NOT_SET if season in (None, '') else int(season), NOT_SET if episode in (None, '') else int(episode))
		except (TypeError, ValueError): return {}
		return self.data.get(key, {})

class ArtworkIndex:
	"""Every stored override, loaded with one query so a directory build adds no per-item queries."""
	def __init__(self, revision=None, rows=()):
		self.revision = revision
		grouped = {}
		for row in rows:
			if valid_row(row): grouped.setdefault((row[0], row[1]), []).append((row[2], row[3], row[4], row[5]))
		self.titles = {k: ArtworkOverrides(v) for k, v in grouped.items()}
		self._empty = ArtworkOverrides()

	def for_title(self, media_type, tmdb_id):
		identity = make_identity(media_type, tmdb_id)
		if not identity: return self._empty
		return self.titles.get((identity[0], identity[1]), self._empty)

_index = None   # last good index, with the revision it was read at
_failed = None  # (revision, time) of the last failed read attempt

def _revision():
	try:
		from modules.kodi_utils import get_property
		return get_property(REVISION_PROP) or ''
	except: return ''

def _bump_revision():
	try:
		from modules.kodi_utils import set_property
		set_property(REVISION_PROP, str(time.time()))
	except: pass

def invalidate_cache():
	"""Call after artwork.db was changed from outside this module."""
	_bump_revision()

def get_index():
	"""The shared index, reloaded when a choice changed since it was read (the language invoker can keep this module alive).
	A failed read is not an empty database: the last good index is kept (an empty one until there is a good read) and, per revision,
	the read is retried at most every RETRY_SECONDS, so a large listing makes a bounded number of attempts and a temporary failure cannot stick."""
	global _index, _failed
	revision, now = _revision(), time.monotonic()
	good = _index
	if good is not None and good.revision == revision: return good
	if _failed is not None and _failed[0] == revision and now - _failed[1] < RETRY_SECONDS: return good or ArtworkIndex(revision)
	rows = artwork_cache.get_all_overrides()
	if rows is None:
		_failed = (revision, now)
		return good or ArtworkIndex(revision)
	_index, _failed = ArtworkIndex(revision, rows), None
	return _index

def get_overrides(media_type, tmdb_id):
	try: return get_index().for_title(media_type, tmdb_id)
	except: return ArtworkOverrides()

def set_override(media_type, tmdb_id, art_type, url, season=None, episode=None):
	identity = make_identity(media_type, tmdb_id, season, episode)
	if not identity or art_type not in ART_TYPES or not valid_art_url(url): return False
	if not artwork_cache.set_override(*identity, art_type, url): return False
	_bump_revision()
	return True

def clear_override(media_type, tmdb_id, art_type, season=None, episode=None):
	identity = make_identity(media_type, tmdb_id, season, episode)
	if not identity or art_type not in ART_TYPES: return False
	if not artwork_cache.delete_override(*identity, art_type): return False
	_bump_revision()
	return True

# ---------------------------------------------------------------------------------------------------------------
# Resolution: one rule for the picker and the listings
# ---------------------------------------------------------------------------------------------------------------

def _number(value):
	try: return None if value in (None, '') else int(value)
	except (TypeError, ValueError): return None

_SHOW_FALLBACK = {t: (('show', t, False),) for t in ('poster', 'fanart', 'landscape', 'clearlogo')}
_STILL_CHAIN = (('season', 'landscape', False), ('season', 'thumb', False), ('show', 'landscape', False))
# Parent overrides consulted per kind and art type, nearest first: (parent scope, art type there, hard)
_CHAINS = {
	'season': _SHOW_FALLBACK,
	'episode': {'poster': (('show', 'poster', False),), 'fanart': (('season', 'fanart', True), ('show', 'fanart', False)),
				'clearlogo': (('season', 'clearlogo', True), ('show', 'clearlogo', False)), 'landscape': _STILL_CHAIN, 'thumb': _STILL_CHAIN},
}

def effective_art(overrides, art_type, season=None, episode=None, distinct='', base='', protect=False, kind='auto'):
	"""(url, source) for the art showing at a scope. source is 'custom' (an override at exactly this scope), 'season' or 'show'
	(inherited override), 'default' (provider art) or ''. kind is None (movie / show), 'season' or 'episode'; 'auto' reads it from season / episode.
	season / episode are canonical TMDb numbers, None where unknown (an unmapped row then takes only show-level parents).
	distinct is art the item really has, base what it falls back to. protect hides an episode's own thumb / landscape (no-spoiler)."""
	season, episode = _number(season), _number(episode)
	if kind == 'auto': kind = 'episode' if episode is not None else 'season' if season is not None else None
	own, scoped = None, overrides if overrides else None
	if scoped:
		if kind is None: own = scoped.exact().get(art_type)
		elif kind == 'season' and season is not None: own = scoped.exact(season).get(art_type)
		elif kind == 'episode' and season is not None and episode is not None and not (protect and art_type in ('thumb', 'landscape')):
			own = scoped.exact(season, episode).get(art_type)
	if own: return own, 'custom'
	if scoped:
		for scope, key, hard in _CHAINS.get(kind, {}).get(art_type, ()):
			if scope == 'season' and season is None: continue
			url = (scoped.exact(season) if scope == 'season' else scoped.exact()).get(key)
			if url and (hard or not distinct): return url, scope
	if distinct: return distinct, 'default'
	return (base, 'default') if base else ('', '')

def _has_choices(overrides, season=None, episode=None):
	if not overrides: return False
	return bool(overrides.exact() or (season is not None and (overrides.exact(season) or (episode is not None and overrides.exact(season, episode)))))

def apply_item_art(art, overrides, kind='movie'):
	"""Movie ('movie') or show ('show') item. Returns a new dict; art is untouched, and returned as is when nothing is stored."""
	if not _has_choices(overrides): return art
	value = lambda art_type: effective_art(overrides, art_type, kind=None, base=art.get(art_type) or '')[0]
	poster, fanart, landscape, clearlogo = (value(i) for i in ('poster', 'fanart', 'landscape', 'clearlogo'))
	out = dict(art)
	out.update(poster=poster, fanart=fanart, landscape=landscape, clearlogo=clearlogo)
	for key, url in (('tvshow.poster', poster), ('tvshow.landscape', landscape), ('tvshow.clearlogo', clearlogo)):
		if key in out: out[key] = url
	out['thumb'] = overrides.exact().get('thumb') or poster or landscape or fanart
	if 'icon' in out: out['icon'] = poster if kind == 'movie' else landscape
	return out

def apply_season_art(art, overrides, season, distinct=None):
	"""Season item. season None (no canonical season identity, e.g. an anime part) takes show-level parents only.
	distinct: the season's own art by type (poster, fanart, landscape, clearlogo), '' where it has none."""
	season = _number(season)
	if not _has_choices(overrides, season) and not (overrides and overrides.exact()): return art
	distinct = distinct or {}
	value = lambda art_type: effective_art(overrides, art_type, season, None, distinct.get(art_type, ''), art.get(art_type) or '', kind='season')[0]
	poster, fanart, landscape, clearlogo = (value(i) for i in ('poster', 'fanart', 'landscape', 'clearlogo'))
	out = dict(art)
	out.update(poster=poster, fanart=fanart, landscape=landscape, clearlogo=clearlogo)
	for key, url in (('season.poster', poster), ('tvshow.poster', poster), ('tvshow.clearlogo', clearlogo), ('icon', landscape)):
		if key in out: out[key] = url
	own_thumb = overrides.exact(season).get('thumb') if season is not None else None
	out['thumb'] = own_thumb or poster or landscape or fanart
	return out

def apply_episode_art(art, overrides, season, episode, ctx=None):
	"""Episode row (episode list, Next Episodes, In Progress, Continue Watching, calendars).
	season / episode are the canonical TMDb numbers, None where the row has none (unmapped anime).
	ctx states what is distinct: 'still' (the episode's own image), 'poster' (anthology), 'season.poster', 'fanart', 'clearlogo',
	and 'masked' (spoilers avoided and unwatched: the still shows nothing of the episode)."""
	season = _number(season)
	episode = _number(episode) if season is not None else None
	if not _has_choices(overrides, season, episode): return art
	ctx = ctx or {}
	masked = bool(ctx.get('masked'))
	def value(art_type, key, distinct='', **kwargs):
		return effective_art(overrides, art_type, season, episode, distinct, art.get(key) or '', kind='episode', **kwargs)[0]
	out = dict(art)
	out['poster'] = value('poster', 'poster', ctx.get('poster', ''))
	out['fanart'] = value('fanart', 'fanart', ctx.get('fanart', ''))
	out['clearlogo'] = value('clearlogo', 'clearlogo', ctx.get('clearlogo', ''))
	out['thumb'] = value('thumb', 'thumb', ctx.get('still', ''), protect=masked)
	out['landscape'] = value('landscape', 'landscape', ctx.get('still', ''), protect=masked)
	if 'icon' in out: out['icon'] = out['thumb']
	out['season.poster'] = effective_art(overrides, 'poster', season, None, ctx.get('season.poster', ''), art.get('season.poster') or '', kind='season')[0]
	for key, art_type in (('tvshow.poster', 'poster'), ('tvshow.landscape', 'landscape'), ('tvshow.clearlogo', 'clearlogo')):
		if key in out: out[key] = effective_art(overrides, art_type, kind=None, base=art.get(key) or '')[0]
	return out

def packet_context(art):
	"""For a cached row packet saved before rows recorded their own context: infers what is distinct from the art alone."""
	still = art.get('thumb') or ''
	return {'still': '' if still in ('', art.get('tvshow.landscape'), art.get('fanart')) else still,
			'season.poster': '' if art.get('season.poster') == art.get('tvshow.poster') else art.get('season.poster') or ''}

def apply_packet_art(art, tmdb_id, season, episode, ctx=None):
	"""For a cached episode row packet: apply to a copy at paint time so the cached packet never holds an override."""
	try:
		overrides = get_overrides('tvshow', tmdb_id)
		if not overrides: return art
		return apply_episode_art(art, overrides, season, episode, ctx if ctx is not None else packet_context(art))
	except: return art

# ---------------------------------------------------------------------------------------------------------------
# Alternate artwork for the selection dialog. Network requests happen here only, never while a listing is built.
# ---------------------------------------------------------------------------------------------------------------

def art_key(url):
	"""Compares one image across sizes: TMDb file name, otherwise the whole URL."""
	url = url or ''
	if url.startswith('https://image.tmdb.org/'): return url.rsplit('/', 1)[-1]
	return url

def _tmdb_images(media_type, tmdb_id, season, episode, art_type):
	"""[(label, [image dicts])] from TMDb for this art type, most specific scope first. Provider failures give no entry."""
	from apis import tmdb_api
	show_type = 'movie' if media_type == 'movie' else 'tv'
	groups = []
	def fetch(function, *args):
		try:
			data = function(*args)
			return data if isinstance(data, dict) else {}
		except: return {}
	def add(data, key):
		items = [i for i in (data.get(key) or []) if isinstance(i, dict) and i.get('file_path') and not i['file_path'].lower().endswith('.svg')]
		if items: groups.append(items)
	if media_type == 'tvshow' and episode is not None and art_type in ('thumb', 'landscape'):
		add(fetch(tmdb_api.tmdb_episode_images, tmdb_id, season, episode), 'stills')
	if media_type == 'tvshow' and season is not None and art_type == 'poster':
		add(fetch(tmdb_api.tmdb_season_images, tmdb_id, season), 'posters')
	key = {'poster': 'posters', 'clearlogo': 'logos'}.get(art_type, 'backdrops')
	add(fetch(tmdb_api.tmdb_media_images, show_type, tmdb_id), key)
	return groups

def fetch_candidates(art_type, media_type, tmdb_id, season=None, episode=None, imdb_id=None, tvdb_id=None):
	"""Alternate images for one art type: TMDb first, then Fanart.tv when a key is set. [{'url', 'preview', 'label'}], empty on failure."""
	results, seen = [], set()
	def add(url, preview, label):
		if not url or url in seen: return
		seen.add(url)
		results.append({'url': url, 'preview': preview or url, 'label': label})
	try:
		for items in _tmdb_images(media_type, tmdb_id, season, episode, art_type):
			for item in items:
				path = item['file_path']
				language = (item.get('iso_639_1') or '').upper()
				size = '%sx%s' % (item.get('width'), item.get('height')) if item.get('width') and item.get('height') else ''
				add(_TMDB_IMAGE % (_TMDB_SIZES[art_type], path), _TMDB_IMAGE % (_TMDB_PREVIEW[art_type], path),
					'TMDb  %s' % '  '.join(i for i in (size, language) if i))
	except: pass
	try:
		from modules.settings import fanarttv_api_key
		from apis.fanarttv_api import artwork_choices
		api_key = fanarttv_api_key()
		if api_key not in _ID_EMPTY:
			ftv_media = 'movie' if media_type == 'movie' else 'tvshow'
			for url in (artwork_choices(ftv_media, api_key, tmdb_id=tmdb_id, imdb_id=imdb_id, tvdb_id=tvdb_id, season=season) or {}).get(art_type) or []:
				add(url, url.replace('/fanart/', '/preview/'), 'Fanart.tv')
	except: pass
	return results
