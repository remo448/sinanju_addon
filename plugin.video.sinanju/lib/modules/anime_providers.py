# -*- coding: utf-8 -*-
"""Which TV providers have at least one TMDb anime title.

The saved result is provider ids only. Show lists stay on the normal TMDb
discover cache, filled when a provider is opened. A check that stops early
leaves the previous ids in place. Before the first finished check, the menu
uses the full TV provider list.
"""
from time import time
from caches.main_cache import main_cache
from modules.kodi_utils import get_property, kodi_player, logger, service_shutting_down

_CACHE_ID = 'anime_watch_providers'
_KEEP_HOURS = 24 * 90
_RESCAN_SECONDS = 7 * 24 * 3600
_START_DELAY = 60
_PAUSE_PROP = 'sinanju.pause_services'

def _catalog():
	from modules.meta_lists import watch_providers_tvshows
	return watch_providers_tvshows()

def _load():
	data = main_cache.get(_CACHE_ID)
	if not isinstance(data, dict): return None
	ids, checked = data.get('ids'), data.get('checked')
	if not isinstance(ids, list) or not isinstance(checked, list): return None
	return data

def providers_for_menu():
	catalog = _catalog()
	data = _load()
	if not data: return catalog
	passed, checked = set(data['ids']), set(data['checked'])
	return [item for item in catalog if item['id'] in passed or item['id'] not in checked]

def _scan_due(data, catalog_ids):
	if not data: return True
	checked = set(data.get('checked') or [])
	if any(provider_id not in checked for provider_id in catalog_ids): return True
	try: return (time() - float(data.get('scanned_at') or 0)) >= _RESCAN_SECONDS
	except: return True

def _busy(player):
	if get_property(_PAUSE_PROP) == 'true': return True
	try: return player.isPlayingVideo() or player.isPlaying()
	except: return False

def _total_results(provider_id, api_key):
	from apis.tmdb_api import get_current_date, get_tmdb
	url = 'https://api.themoviedb.org/3/discover/tv?api_key=%s&sort_by=popularity.desc&with_keywords=210024&watch_region=US' \
		'&with_watch_providers=%s&include_null_first_air_dates=false&first_air_date.lte=%s&page=1' \
		% (api_key, provider_id, get_current_date())
	try: response = get_tmdb(url)
	except: return None
	if response is None or getattr(response, 'status_code', 0) != 200: return None
	try: payload = response.json()
	except: return None
	if not isinstance(payload, dict) or 'total_results' not in payload: return None
	try: return int(payload.get('total_results') or 0)
	except: return None

def run_scan(monitor):
	from apis.tmdb_api import tmdb_api_key
	catalog = _catalog()
	catalog_ids = [item['id'] for item in catalog]
	if not _scan_due(_load(), catalog_ids): return
	api_key = tmdb_api_key()
	if api_key in (None, 'empty_setting', ''):
		logger('AnimeProviderScan', 'skipped, no TMDb API key')
		return
	if monitor.waitForAbort(_START_DELAY): return
	if service_shutting_down(monitor): return
	player = kodi_player()
	passed, checked = [], []
	for item in catalog:
		if service_shutting_down(monitor): return
		while _busy(player):
			if monitor.waitForAbort(5) or service_shutting_down(monitor): return
		count = _total_results(item['id'], api_key)
		if count is None:
			if monitor.waitForAbort(2) or service_shutting_down(monitor): return
			count = _total_results(item['id'], api_key)
		if count is None:
			logger('AnimeProviderScan', 'stopped at %s, list unchanged' % item.get('name'))
			return
		checked.append(item['id'])
		if count >= 1: passed.append(item['id'])
	if not passed:
		logger('AnimeProviderScan', 'found none, list unchanged')
		return
	main_cache.set(_CACHE_ID, {'ids': passed, 'checked': checked, 'scanned_at': time()}, expiration=_KEEP_HOURS)
	logger('AnimeProviderScan', 'kept %s of %s' % (len(passed), len(checked)))
