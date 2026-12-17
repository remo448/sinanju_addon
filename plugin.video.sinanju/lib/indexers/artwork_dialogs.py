# -*- coding: utf-8 -*-
# Change Artwork dialog flow. Adapted from TMDb Helper's modify_artwork.py (jurialmunkey, GPL-3.0-or-later):
# pick the scope (episode, season, show), pick the art type, then choose an image, browse, type a URL or restore the default.
import json
from modules import kodi_utils, artwork
# logger = kodi_utils.logger

IMAGE_MASK = '.jpg|.png|.gif|.bmp|.tif|.jpeg|.tga|.tiff|.webp'
SOURCE_NAMES = {'season': 'Season', 'show': 'TV Show'}

def _scopes(media_type, season, episode):
	"""[(label, season, episode)], most specific first, as TMDb Helper offers them."""
	if media_type == 'movie': return [('Movie', None, None)]
	scopes = []
	if episode != artwork.NOT_SET: scopes.append(('Episode', season, episode))
	if season != artwork.NOT_SET: scopes.append(('Season %s' % season if season else 'Specials', season, None))
	scopes.append(('TV Show', None, None))
	return scopes

def _select(values, items, heading, **kwargs):
	# Sinanju's own list; line2 is only drawn when multi_line is on.
	multi_line = 'true' if any(i.get('line2') for i in items) else 'false'
	# The narrow window is too short for the preview beside the list; a list with previews uses the full-width window, whose panel contains it.
	narrow = 'false' if any(i.get('icon') for i in items) else 'true'
	return kodi_utils.select_dialog(values, items=json.dumps(items), heading=heading, narrow_window=narrow, multi_line=multi_line, **kwargs)

def _title_meta(media_type, tmdb_id):
	"""Cached metadata for ids and default artwork. {} when unavailable."""
	try:
		from modules import settings
		from modules.utils import get_datetime
		from modules.metadata import movie_meta, tvshow_meta
		function = movie_meta if media_type == 'movie' else tvshow_meta
		args = ('tmdb_id', tmdb_id, settings.tmdb_api_key(), settings.mpaa_region(), get_datetime())
		return function(*args) or {}
	except: return {}

def _episode_still(meta, season, episode):
	try:
		from modules.metadata import episodes_meta
		item = next((i for i in episodes_meta(season, meta) or [] if i.get('episode') == episode), None)
		return (item or {}).get('thumb') or ''
	except: return ''

def _defaults(meta, season, episode):
	"""{art_type: (distinct, base)} for a scope: the item's own provider art, and the art it falls back to."""
	poster, fanart = meta.get('poster') or '', meta.get('fanart') or ''
	landscape = meta.get('landscape') or fanart
	base = {'poster': poster, 'fanart': fanart, 'landscape': landscape, 'clearlogo': meta.get('clearlogo') or '', 'thumb': poster or landscape or fanart}
	distinct = dict.fromkeys(artwork.ART_TYPES, '')
	if season is not None:
		try:
			path = next((i.get('poster_path') for i in meta.get('season_data') or [] if i.get('season_number') == season), None)
			if path: distinct['poster'] = path if str(path).startswith('http') else 'https://image.tmdb.org/t/p/w780%s' % path
		except: pass
	if episode is not None:
		base['thumb'] = landscape or fanart
		distinct['poster'] = ''
		distinct['thumb'] = distinct['landscape'] = _episode_still(meta, season, episode)
	return {i: (distinct[i], base[i]) for i in artwork.ART_TYPES}

def _effective(overrides, art_type, season, episode, defaults):
	"""What the listing shows at this scope: the same artwork.effective_art the listings use."""
	if art_type == 'thumb' and episode is None:  # a movie, show or season thumb is the poster, landscape or fanart unless chosen
		url, source = artwork.effective_art(overrides, 'thumb', season, None)
		if source: return url, source
		derived = next((i for i in (_effective(overrides, kind, season, episode, defaults) for kind in ('poster', 'landscape', 'fanart')) if i[0]), ('', ''))
		return derived[0], 'default' if derived[1] == 'custom' else derived[1]
	distinct, base = defaults.get(art_type, ('', ''))
	url, source = artwork.effective_art(overrides, art_type, season, episode, distinct, base)
	# An episode's own thumbnail / landscape is hidden by Avoid Episode Spoilers until it is watched, and whether this one is watched is not
	# looked up here: with that setting on it is reported as saved, not as what is displayed.
	if source == 'custom' and episode is not None and art_type in ('thumb', 'landscape') and _spoilers_avoided(): source = 'saved'
	return url, source

def _spoilers_avoided():
	try:
		from modules import settings
		return bool(settings.avoid_episode_spoilers())
	except Exception: return True

def _status(source):
	if source == 'saved': return 'Saved custom artwork'
	if source == 'custom': return 'Custom'
	if source in SOURCE_NAMES: return 'Inherited from %s' % SOURCE_NAMES[source]
	return 'Default'

def _pick_available(heading, art_type, media_type, tmdb_id, season, episode, current, source, meta):
	kodi_utils.show_busy_dialog()
	try: candidates = artwork.fetch_candidates(art_type, media_type, tmdb_id, season, episode, meta.get('imdb_id'), meta.get('tvdb_id'))
	except: candidates = []
	finally: kodi_utils.hide_busy_dialog()
	if not candidates:
		kodi_utils.notification('No alternate artwork found', 3500)
		return None
	# Kodi's own detailed list: wide images (fanart, landscape, logos) get a wide preview, posters a tall one.
	current_key = artwork.art_key(current)
	label, listitems, focus = artwork.ART_LABELS[art_type], [], -1
	for count, item in enumerate(candidates):
		listitem = kodi_utils.make_listitem()
		listitem.setLabel('%02d. %s  %s' % (count + 1, label, item['label']))
		is_current = bool(current_key) and artwork.art_key(item['url']) == current_key
		if is_current:
			if focus < 0: focus = count
			listitem.setLabel2('[B]SAVED CUSTOM ARTWORK[/B]' if source == 'saved' else '[B]CURRENT[/B] (%s)' % _status(source).lower())
		listitem.setArt({'icon': item['preview'], 'thumb': item['preview']})
		listitems.append(listitem)
	choice = kodi_utils.kodi_dialog().select('%s: choose an image' % heading, listitems, useDetails=True, preselect=focus)
	return candidates[choice]['url'] if choice is not None and choice >= 0 else None

def _pick_url(current):
	url = kodi_utils.kodi_dialog().input('Image URL', defaultt=current or '')
	return (url or '').strip() or None

def _pick_file(heading, current):
	start = current if current and '://' not in current else ''
	return kodi_utils.kodi_dialog().browseSingle(2, heading, 'files', IMAGE_MASK, True, False, start) or None

def _change_art_type(art_type, scope_label, media_type, tmdb_id, season, episode, title, meta, defaults):
	"""One art type at one scope. True when the stored choice changed."""
	label = artwork.ART_LABELS[art_type]
	overrides = artwork.get_overrides(media_type, tmdb_id)
	current = overrides.exact(season, episode).get(art_type)
	showing, source = _effective(overrides, art_type, season, episode, defaults)
	actions = [('available', 'Choose from available artwork'), ('browse', 'Browse for a local image'), ('url', 'Enter an image URL')]
	if current: actions.append(('restore', 'Restore default artwork'))
	heading = '%s %s' % (scope_label, label)
	action = _select([i[0] for i in actions], [{'line1': i[1]} for i in actions], heading)
	if not action: return False
	if action == 'restore':
		if not kodi_utils.confirm_dialog(heading='Restore default %s?' % label.lower(), text='Remove your custom %s for %s?' % (label.lower(), title or scope_label), ok_label='Restore', cancel_label='Cancel', default_control=10): return False
		if artwork.clear_override(media_type, tmdb_id, art_type, season, episode): return True
		kodi_utils.notification('Could not restore default artwork', 3500)
		return False
	if action == 'available': url = _pick_available(heading, art_type, media_type, tmdb_id, season, episode, showing, source, meta)
	elif action == 'browse': url = _pick_file(heading, current)
	else: url = _pick_url(current)
	if not url: return False
	if not artwork.valid_art_url(url):
		kodi_utils.notification('Not a valid image address', 3500)
		return False
	if not url.lower().startswith(('http://', 'https://')):
		url = artwork.import_local_file(url)
		if not url:
			kodi_utils.notification('That is not a usable image file', 3500)
			return False
	if artwork.set_override(media_type, tmdb_id, art_type, url, season, episode): return True
	kodi_utils.notification('Could not save artwork', 3500)
	return False

def _scope_menu(scope, media_type, tmdb_id, title, meta):
	label, season, episode = scope
	changed = False
	defaults = _defaults(meta, season, episode)
	while True:
		overrides = artwork.get_overrides(media_type, tmdb_id)
		items = []
		for art_type in artwork.ART_TYPES:
			url, source = _effective(overrides, art_type, season, episode, defaults)
			items.append({'line1': artwork.ART_LABELS[art_type], 'line2': _status(source), 'icon': url})
		art_type = _select(list(artwork.ART_TYPES), items, 'Change %s Artwork' % label)
		if not art_type: return changed
		if _change_art_type(art_type, label, media_type, tmdb_id, season, episode, title, meta, defaults): changed = True

def refresh_listings():
	"""Rebuild the widgets and the open list. Same mechanism the other context menu actions use; no restart needed."""
	try:
		kodi_utils.clear_plugin_dir_cache()
		kodi_utils.kodi_refresh()
		kodi_utils.container_refresh()
	except: pass

def change_artwork_choice(params):
	"""Context menu entry point. params: media_type (movie | tvshow), tmdb_id, optional season / episode and title."""
	identity = artwork.make_identity(params.get('media_type'), params.get('tmdb_id'), params.get('season'), params.get('episode'))
	if not identity:
		kodi_utils.notification('Artwork cannot be changed: this item has no TMDb ID', 4000)
		return False
	media_type, tmdb_id, season, episode = identity
	title = params.get('title') or ''
	scopes = _scopes(media_type, season, episode)
	meta = _title_meta(media_type, tmdb_id)
	changed = False
	while True:
		if len(scopes) == 1: scope = scopes[0]
		else:
			scope = _select(scopes, [{'line1': i[0]} for i in scopes], 'Change Artwork For')
			if not scope: break
		if _scope_menu(scope, media_type, tmdb_id, title, meta): changed = True
		if len(scopes) == 1: break
	if changed: refresh_listings()
	return changed
