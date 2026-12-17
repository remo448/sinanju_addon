# -*- coding: utf-8 -*-
import json
import re
import time
import requests
from urllib.parse import unquote, quote, quote_plus
from caches import trakt_cache
from caches.settings_cache import get_setting, set_setting, settings_cache

def _trakt_setting(setting_id, fallback=''):
	from caches.settings_cache import live_setting
	val = live_setting(setting_id, fallback)
	if val in (None, '', '0', 'empty_setting'): return fallback
	return val
from caches.main_cache import cache_object
from caches.lists_cache import lists_cache_object
from modules import kodi_utils, settings, list_sort
from modules.http_defaults import META_API_TIMEOUT
from modules.metadata import movie_meta_external_id, tvshow_meta_external_id
from modules.utils import get_datetime, timedelta, replace_html_codes, copy2clip, make_qrcode, make_tinyurl, \
							device_auth_complete_url, device_auth_site_label, authorise_wait_text, \
							TaskPool, jsondate_to_datetime as js2date
# logger = kodi_utils.logger

# Trakt API max per-page limit (reducing to 250; see https://github.com/trakt/trakt-api/discussions/681 / #775)
TRAKT_PAGE_LIMIT = 250
# Season progress is capped at 100 per page (discussion #775).
# full,progress keeps show metadata and the seasons array together.
TRAKT_WATCHED_PROGRESS_PAGE_LIMIT = 100
TRAKT_WATCHED_SHOWS_EXTENDED = 'full,progress'
TRAKT_API_URL = 'https://api.trakt.tv/%s'
TRAKT_AUTH_URL = 'https://auth.trakt.tv/%s'
_TRAKT_REFRESHING_PROP = 'sinanju.trakt_refreshing_token'
_TRAKT_DEAD_GRANT_PROP = 'sinanju.trakt_refresh_dead'

def _trakt_user_agent():
	# Cloudflare in front of api.trakt.tv blocks the default python-requests agent.
	try:
		version = kodi_utils.addon_info('version') or '3.0.9'
	except Exception:
		version = '3.0.9'
	return 'plugin.video.sinanju/%s' % version

def _trakt_oauth_headers(client_id):
	return {
		'Content-Type': 'application/json', 'trakt-api-version': '2', 'trakt-api-key': client_id,
		'User-Agent': _trakt_user_agent(),
	}

def _valid_device_codes(payload):
	if not isinstance(payload, dict): return False
	try: expires_in = int(payload.get('expires_in'))
	except (TypeError, ValueError): return False
	try: interval = int(payload.get('interval') or 1)
	except (TypeError, ValueError): interval = 1
	if expires_in <= 0 or interval <= 0: return False
	return bool(payload.get('device_code') and payload.get('user_code'))

def _trakt_oauth_error_detail(status_code, payload, text=''):
	detail = ''
	if isinstance(payload, dict):
		detail = payload.get('error_description') or payload.get('error') or ''
	if not detail: detail = (text or '').strip() or 'No details returned.'
	return (
		'Trakt client keys failed.[CR]Trakt rejected the client ID (HTTP %s).[CR]%s[CR][CR]'
		'In Meta Accounts > Trakt, use [B]Restore Default Client ID Key[/B] and [B]Restore Default Client Secret Key[/B], then Authorise again.'
		% (status_code, detail)
	)

def _trakt_token_usable():
	if not _trakt_setting('trakt.token'): return False
	try: expires_at = float(_trakt_setting('trakt.expires', '0'))
	except: expires_at = 0.0
	return time.time() < expires_at

def _clear_trakt_dead_grant():
	try: kodi_utils.clear_property(_TRAKT_DEAD_GRANT_PROP)
	except: pass

def _trakt_wait_for_refresh():
	while kodi_utils.get_property(_TRAKT_REFRESHING_PROP) == 'true':
		kodi_utils.logger('refreshing trakt token', '')
		kodi_utils.sleep(250)

def _catalogue_page_limit():
	return settings.catalogue_page_limit()

def _trakt_fetch_page_limit(base_params):
	ext = str((base_params or {}).get('extended') or '').lower()
	if 'progress' in ext: return TRAKT_WATCHED_PROGRESS_PAGE_LIMIT
	return TRAKT_PAGE_LIMIT

def no_client_key():
	kodi_utils.ok_dialog(heading='Trakt', text='Trakt Client ID Key is not set.')
	return None

def no_secret_key():
	kodi_utils.ok_dialog(heading='Trakt', text='Trakt Client Secret Key is not set.')
	return None

def get_trakt(params):
	if params.get('fetch_all'):
		return get_trakt_all(params)
	result = call_trakt(params['path'] % params.get('path_insert', ''), params=params.get('params', {}), data=params.get('data'), is_delete=params.get('is_delete', False),
						with_auth=params.get('with_auth', False), method=params.get('method'), pagination=params.get('pagination', True), page_no=params.get('page_no', 1))
	return result[0] if params.get('pagination', True) else result

def get_trakt_all(params):
	path = params['path'] % params.get('path_insert', '')
	base_params = dict(params.get('params') or {})
	method = params.get('method')
	page_limit = _trakt_fetch_page_limit(base_params)
	sort_by, sort_how = 'rank', 'asc'
	all_items = []
	page_no, max_pages = 1, 80
	progress = params.get('progress')
	progress_label = params.get('progress_label') or ''
	progress_span = params.get('progress_span') or (0, 100)
	while page_no <= max_pages:
		if progress and progress_label:
			kodi_utils.sync_progress_page(progress, progress_label, progress_span[0], progress_span[1], page_no)
		query = dict(base_params)
		query['limit'] = page_limit
		page_method = method if page_no == 1 else (None if method == 'sort_by_headers' else method)
		packed = call_trakt(path, params=query, data=params.get('data'), is_delete=params.get('is_delete', False),
						with_auth=params.get('with_auth', False), method=page_method, pagination=True, page_no=page_no,
						include_limit=True)
		if not packed:
			if page_no == 1: return None
			break
		result, _header_pages, applied_limit = packed
		if result is None:
			if page_no == 1: return None
			break
		if isinstance(result, dict) and 'data' in result:
			sort_by, sort_how = result.get('sort_by', sort_by), result.get('sort_how', sort_how)
			chunk = result.get('data') or []
		elif isinstance(result, list): chunk = result
		else: break
		if not chunk: break
		all_items.extend(chunk)
		# Trakt may apply a smaller page than the 250 we asked for. A full page at
		# that applied size still has a next page (discussion #775).
		if len(chunk) < (applied_limit or page_limit): break
		page_no += 1
		if page_no > 1: kodi_utils.sleep(100)
	if progress and progress_label:
		kodi_utils.sync_progress(progress, progress_label, progress_span[1])
	if method == 'sort_by_headers':
		return {'sort_by': sort_by, 'sort_how': sort_how, 'data': all_items}
	return all_items

def call_trakt(path, params={}, data=None, is_delete=False, with_auth=True, method=None, pagination=False, page_no=1, include_limit=False):
	def send_query():
		resp = None
		if with_auth:
			_trakt_wait_for_refresh()
			if kodi_utils.get_property(_TRAKT_DEAD_GRANT_PROP) != 'true':
				try: expires_at = float(_trakt_setting('trakt.expires', '0'))
				except: expires_at = 0.0
				if time.time() > expires_at: trakt_refresh_token()
			token = _trakt_setting('trakt.token')
			if token: req_headers['Authorization'] = 'Bearer ' + token
		try:
			if method:
				if method == 'post': resp = requests.post(endpoint % path, headers=req_headers, timeout=META_API_TIMEOUT)
				elif method == 'delete': resp = requests.delete(endpoint % path, headers=req_headers, timeout=META_API_TIMEOUT)
				else: resp = requests.get(endpoint % path, params=params, headers=req_headers, timeout=META_API_TIMEOUT)
			elif data is not None:
				assert not params
				resp = requests.post(endpoint % path, json=data, headers=req_headers, timeout=META_API_TIMEOUT)
			elif is_delete: resp = requests.delete(endpoint % path, headers=req_headers, timeout=META_API_TIMEOUT)
			else: resp = requests.get(endpoint % path, params=params, headers=req_headers, timeout=META_API_TIMEOUT)
			resp.raise_for_status()
		except Exception as e: kodi_utils.logger('Trakt Error', str(e))
		return resp
	endpoint = TRAKT_AUTH_URL if str(path or '').lstrip('/').startswith('oauth/') else TRAKT_API_URL
	CLIENT_ID = settings.trakt_client()
	if CLIENT_ID in (None, 'empty_setting', ''): return no_client_key()
	req_headers = _trakt_oauth_headers(CLIENT_ID)
	if pagination: params['page'] = page_no
	response = send_query()
	try: status_code = response.status_code
	except: return None
	headers = response.headers
	if status_code == 401:
		if with_auth and settings.trakt_user_active() and kodi_utils.get_property(_TRAKT_DEAD_GRANT_PROP) != 'true' and trakt_refresh_token():
			response = send_query()
			try: status_code = response.status_code
			except: return None
			headers = response.headers
		else: return None
	elif status_code == 429:
		if 'Retry-After' in headers:
			kodi_utils.sleep(1000 * headers['Retry-After'])
			response = send_query()
			try: headers = response.headers
			except: return None
	response.encoding = 'utf-8'
	result = response.json() if 'json' in headers.get('Content-Type', '') else response.text
	if method == 'sort_by_headers':
		sort_by, sort_how = headers.get('X-Sort-By', 'title'), headers.get('X-Sort-How', 'asc')
		result = {'sort_by': sort_by, 'sort_how': sort_how, 'data': result}
	if pagination:
		try: page_count = int(headers.get('X-Pagination-Page-Count', page_no))
		except: page_count = page_no
		if include_limit:
			applied_limit = 0
			try: applied_limit = int(headers.get('X-Pagination-Limit') or 0)
			except: applied_limit = 0
			if applied_limit <= 0:
				try: applied_limit = int((params or {}).get('limit') or 0)
				except: applied_limit = 0
			return (result, page_count, applied_limit)
		return (result, page_count)
	else: return result

def _trakt_using_custom_keys():
	from modules.http_defaults import shipped_setting
	try:
		default_client = shipped_setting('trakt.client')
		default_secret = shipped_setting('trakt.secret')
	except Exception:
		return True
	if not default_client or not default_secret:
		return True
	return settings.trakt_client() != default_client or settings.trakt_secret() != default_secret

def _trakt_request_device_code(client_id):
	response = requests.post(
		TRAKT_AUTH_URL % 'oauth/device/code', json={'client_id': client_id},
		headers=_trakt_oauth_headers(client_id), timeout=META_API_TIMEOUT)
	try: payload = response.json()
	except: payload = None
	return response.status_code, payload, response.text

def _offer_trakt_key_restore(message):
	if _trakt_using_custom_keys():
		restore = kodi_utils.confirm_dialog(
			heading='Trakt Authorise',
			text='%s[CR][CR]Restore Sinanju default Client ID and Secret now?' % message,
			ok_label='Restore Defaults', cancel_label='Cancel'
		)
		if restore:
			from caches.settings_cache import restore_setting_default
			restore_setting_default({'setting_id': 'trakt.client', 'silent': 'true'})
			restore_setting_default({'setting_id': 'trakt.secret', 'silent': 'true'})
			kodi_utils.notification('Trakt default keys restored — try Authorise again', 4000)
		return
	kodi_utils.ok_dialog(heading='Trakt', text=message)

def trakt_get_device_code():
	CLIENT_ID = settings.trakt_client()
	if CLIENT_ID in (None, 'empty_setting', ''): return no_client_key()
	try:
		status, payload, text = _trakt_request_device_code(CLIENT_ID)
		if status == 200 and _valid_device_codes(payload):
			return payload
		message = _trakt_oauth_error_detail(status, payload, text) if status else 'Trakt client keys failed.[CR]No response from Trakt.'
	except Exception as e:
		status, message = 0, 'Trakt client keys failed.[CR]Could not reach Trakt: %s' % str(e)
	if status:
		_offer_trakt_key_restore(message)
	else:
		kodi_utils.ok_dialog(heading='Trakt', text=message)
	return None

def trakt_test_credentials():
	CLIENT_ID = settings.trakt_client()
	if CLIENT_ID in (None, 'empty_setting', ''):
		return False, 'Trakt Client ID Key is not set.'
	CLIENT_SECRET = settings.trakt_secret()
	if CLIENT_SECRET in (None, 'empty_setting', ''):
		return False, 'Trakt Client Secret Key is not set.'
	try:
		status, payload, text = _trakt_request_device_code(CLIENT_ID)
		if status == 200 and _valid_device_codes(payload):
			return True, 'Trakt client keys are valid.'
		return False, _trakt_oauth_error_detail(status, payload, text)
	except Exception as e:
		return False, 'Trakt client keys failed.[CR]Could not reach Trakt: %s' % str(e)

def trakt_get_device_token(device_codes):
	CLIENT_ID = settings.trakt_client()
	if CLIENT_ID in (None, 'empty_setting', ''): return no_client_key()
	CLIENT_SECRET = settings.trakt_secret()
	if CLIENT_SECRET in (None, 'empty_setting', ''): return no_secret_key()
	result = None
	canceled = False
	fail_reason = None
	try:
		if not _valid_device_codes(device_codes): return None
		headers = _trakt_oauth_headers(CLIENT_ID)
		data = {'code': device_codes['device_code'], 'client_id': CLIENT_ID, 'client_secret': CLIENT_SECRET}
		start = time.time()
		expires_in = int(device_codes['expires_in'])
		sleep_interval = max(int(device_codes.get('interval') or 5), 1)
		user_code = str(device_codes['user_code'])
		auth_url = device_auth_complete_url(device_codes, user_code, fallback='https://trakt.tv/activate', style='path')
		qr_code = make_qrcode(auth_url) or ''
		short_url = make_tinyurl(auth_url)
		copy2clip(auth_url)
		content = authorise_wait_text(user_code, device_auth_site_label(device_codes, 'https://trakt.tv/activate'), short_url)
		progressDialog = kodi_utils.progress_dialog('Trakt Authorise', qr_code, keep_on_pause=True)
		progressDialog.update(content, 0)
		time_passed = 0
		logged_poll = False
		while not progressDialog.iscanceled() and time_passed < expires_in:
			if kodi_utils.sleep_while_authorising(progressDialog, max(sleep_interval, 1)): break
			time_passed = time.time() - start
			if time_passed >= expires_in: break
			try:
				response = requests.post(TRAKT_AUTH_URL % 'oauth/device/token', data=json.dumps(data), headers=headers, timeout=META_API_TIMEOUT)
				status_code = response.status_code
			except Exception as e:
				# Android drops the connection when the app is backgrounded for the browser.
				# Keep the code window up and try again.
				if not logged_poll:
					kodi_utils.logger('Trakt', 'device poll will keep waiting: %s' % e)
					logged_poll = True
				continue
			if status_code == 200:
				result = response.json()
				break
			elif status_code == 400:
				logged_poll = False
				progressDialog.update(content, int(100 * time_passed/expires_in))
			elif status_code == 429:
				try: extra = int(response.headers.get('Retry-After') or 0)
				except: extra = 0
				sleep_interval = max(sleep_interval + 1, extra)
				progressDialog.update(content, int(100 * time_passed/expires_in))
			elif status_code == 418:
				fail_reason = 'Trakt authorisation denied'
				break
			elif status_code == 410:
				fail_reason = 'Trakt authorisation expired — try Authorise again'
				break
			elif status_code == 409:
				fail_reason = 'Trakt authorisation already used — try Authorise again'
				break
			elif status_code == 404:
				fail_reason = 'Trakt authorisation failed — try Authorise again'
				break
			else:
				if not logged_poll:
					kodi_utils.logger('Trakt', 'device poll will keep waiting: HTTP %s' % status_code)
					logged_poll = True
				continue
		canceled = progressDialog.iscanceled()
		if not result and not canceled and not fail_reason and time.time() - start >= expires_in:
			fail_reason = 'Trakt authorisation expired — try Authorise again'
		try: progressDialog.close()
		except: pass
	except: pass
	if canceled:
		return 'canceled'
	if fail_reason:
		kodi_utils.notification(fail_reason, 3000)
		return 'failed'
	return result

def trakt_refresh_token():
	if kodi_utils.get_property(_TRAKT_DEAD_GRANT_PROP) == 'true':
		return False
	if kodi_utils.get_property(_TRAKT_REFRESHING_PROP) == 'true':
		_trakt_wait_for_refresh()
		return _trakt_token_usable()
	kodi_utils.set_property(_TRAKT_REFRESHING_PROP, 'true')
	try:
		CLIENT_ID = settings.trakt_client()
		CLIENT_SECRET = settings.trakt_secret()
		if CLIENT_ID in (None, 'empty_setting', '') or CLIENT_SECRET in (None, 'empty_setting', ''):
			return False
		from caches.settings_cache import reload_auth_from_db
		reload_auth_from_db('trakt.token', 'trakt.refresh', 'trakt.expires')
		if _trakt_token_usable():
			return True
		used_refresh = _trakt_setting('trakt.refresh')
		if not used_refresh:
			return False
		data = {
			'client_id': CLIENT_ID, 'client_secret': CLIENT_SECRET,
			'grant_type': 'refresh_token', 'refresh_token': used_refresh}
		response = requests.post(TRAKT_AUTH_URL % 'oauth/token', json=data, headers=_trakt_oauth_headers(CLIENT_ID), timeout=META_API_TIMEOUT)
		if response.status_code == 200:
			payload = response.json()
			set_setting('trakt.token', payload['access_token'])
			set_setting('trakt.refresh', payload['refresh_token'])
			set_setting('trakt.expires', str(time.time() + payload['expires_in']))
			_clear_trakt_dead_grant()
			from modules.meta_auth_alerts import clear_alert
			clear_alert('trakt')
			return True
		reload_auth_from_db('trakt.token', 'trakt.refresh', 'trakt.expires')
		if _trakt_token_usable() and _trakt_setting('trakt.refresh') != used_refresh:
			return True
		from modules.meta_auth_alerts import is_dead_grant, maybe_notify_refresh_failure
		if is_dead_grant(response.status_code, response.text):
			kodi_utils.set_property(_TRAKT_DEAD_GRANT_PROP, 'true')
			maybe_notify_refresh_failure('trakt', response.status_code, response.text)
		return False
	except: return False
	finally:
		kodi_utils.clear_property(_TRAKT_REFRESHING_PROP)

def trakt_authenticate(dummy=''):
	code = trakt_get_device_code()
	if not code:
		return False
	token = trakt_get_device_token(code)
	if token == 'canceled':
		kodi_utils.notification('Trakt Authorisation Canceled', 3000)
		return False
	if token == 'failed':
		return False
	if isinstance(token, dict) and token.get('access_token') and token.get('refresh_token'):
		set_setting('trakt.token', token['access_token'])
		set_setting('trakt.refresh', token['refresh_token'])
		set_setting('trakt.expires', str(time.time() + int(token.get('expires_in') or 604800)))
		try:
			user = call_trakt('/users/me')
			set_setting('trakt.user', str(user['username']))
		except: set_setting('trakt.user', 'Trakt User')
		try:
			from caches.settings_cache import sync_kodi_profile_context
			sync_kodi_profile_context()
		except: pass
		settings.offer_watched_provider(1, 'Trakt')
		from modules.meta_auth_alerts import clear_alert
		_clear_trakt_dead_grant()
		clear_alert('trakt')
		kodi_utils.sleep(1000)
		kodi_utils.notification('Trakt Account Authorised', 3000)
		try:
			status = trakt_sync_activities(force_update=True)
		except Exception as e:
			kodi_utils.logger('Trakt', 'Post-auth sync failed: %s' % e)
			status = 'failed'
		settings.notify_post_auth_sync('Trakt', status)
		return True
	kodi_utils.notification('Trakt Error Authorising', 3000)
	return False

def trakt_revoke_authentication(dummy=''):
	if not kodi_utils.confirm_revoke('Trakt'): return
	from modules.meta_auth_alerts import clear_alert
	clear_alert('trakt')
	_clear_trakt_dead_grant()
	token = _trakt_setting('trakt.token')
	CLIENT_ID = settings.trakt_client()
	CLIENT_SECRET = settings.trakt_secret()
	set_setting('trakt.user', 'empty_setting')
	set_setting('trakt.expires', '0')
	set_setting('trakt.token', '0')
	set_setting('trakt.refresh', '0')
	set_setting('trakt.next_daily_clear', '0')
	settings.fallback_watched_provider_on_revoke(1)
	trakt_cache.clear_all_trakt_cache_data(silent=True, refresh=False)
	kodi_utils.notification('Trakt Account Authorisation Reset', 3000)
	if not token or CLIENT_ID in (None, 'empty_setting', '') or CLIENT_SECRET in (None, 'empty_setting', ''):
		return
	try:
		requests.post(
			TRAKT_AUTH_URL % 'oauth/revoke',
			json={'token': token, 'client_id': CLIENT_ID, 'client_secret': CLIENT_SECRET},
			headers=_trakt_oauth_headers(CLIENT_ID), timeout=META_API_TIMEOUT)
	except: pass

def trakt_movies_related(imdb_id):
	limit = _catalogue_page_limit()
	string = 'trakt_movies_related_%s_%s' % (imdb_id, limit)
	params = {'path': 'movies/%s/related?extended=full', 'path_insert': imdb_id, 'params': {'limit': limit}}
	return lists_cache_object(get_trakt, string, params)

def trakt_movies_trending(page_no):
	limit = _catalogue_page_limit()
	string = 'trakt_movies_trending_%s_%s' % (page_no, limit)
	params = {'path': 'movies/trending/%s', 'params': {'limit': limit}, 'page_no': page_no}
	return lists_cache_object(get_trakt, string, params)

def trakt_movies_trending_recent(page_no):
	current_year = get_datetime().year
	years = '%s-%s' % (str(current_year-1), str(current_year))
	limit = _catalogue_page_limit()
	string = 'trakt_movies_trending_recent_%s_%s' % (page_no, limit)
	params = {'path': 'movies/trending/%s', 'params': {'limit': limit, 'years': years}, 'page_no': page_no}
	return lists_cache_object(get_trakt, string, params)

def trakt_movies_top10_boxoffice(page_no):
	string = 'trakt_movies_top10_boxoffice'
	params = {'path': 'movies/boxoffice/%s', 'pagination': False}
	return lists_cache_object(get_trakt, string, params)

def trakt_movies_most_watched(page_no):
	limit = _catalogue_page_limit()
	string = 'trakt_movies_most_watched_%s_%s' % (page_no, limit)
	params = {'path': 'movies/watched/daily/%s', 'params': {'limit': limit}, 'page_no': page_no}
	return lists_cache_object(get_trakt, string, params)

def trakt_movies_most_favorited(page_no):
	limit = _catalogue_page_limit()
	string = 'trakt_movies_most_favorited%s_%s' % (page_no, limit)
	params = {'path': 'movies/favorited/daily/%s', 'params': {'limit': limit}, 'page_no': page_no}
	return lists_cache_object(get_trakt, string, params)

def trakt_recommendations(media_type):
	string = 'trakt_recommendations_%s' % (media_type)
	params = {'path': '/recommendations/%s', 'path_insert': media_type, 'with_auth': True,
				'params': {'limit': 50, 'ignore_collected': 'true', 'ignore_watchlisted': 'true'}, 'pagination': False}
	return trakt_cache.cache_trakt_object(get_trakt, string, params)

def trakt_tv_related(imdb_id):
	limit = _catalogue_page_limit()
	string = 'trakt_tv_related_%s_%s' % (imdb_id, limit)
	params = {'path': 'shows/%s/related?extended=full', 'path_insert': imdb_id, 'params': {'limit': limit}}
	return lists_cache_object(get_trakt, string, params)

def trakt_tv_trending(page_no):
	limit = _catalogue_page_limit()
	string = 'trakt_tv_trending_%s_%s' % (page_no, limit)
	# params = {'path': 'shows/trending/%s', 'params': {'genres': '-anime', 'limit': 20}, 'page_no': page_no}
	params = {'path': 'shows/trending/%s', 'params': {'limit': limit}, 'page_no': page_no}
	return lists_cache_object(get_trakt, string, params)

def trakt_tv_trending_recent(page_no):
	current_year = get_datetime().year
	years = '%s-%s' % (str(current_year-1), str(current_year))
	limit = _catalogue_page_limit()
	string = 'trakt_tv_trending_recent_%s_%s' % (page_no, limit)
	# params = {'path': 'shows/trending/%s', 'params': {'genres': '-anime', 'years': years, 'limit': 20}, 'page_no': page_no}
	params = {'path': 'shows/trending/%s', 'params': {'years': years, 'limit': limit}, 'page_no': page_no}
	return lists_cache_object(get_trakt, string, params)

def trakt_tv_most_watched(page_no):
	limit = _catalogue_page_limit()
	string = 'trakt_tv_most_watched_%s_%s' % (page_no, limit)
	params = {'path': 'shows/watched/daily/%s', 'params': {'genres': '-anime', 'limit': limit}, 'page_no': page_no}
	return lists_cache_object(get_trakt, string, params)

def trakt_tv_most_favorited(page_no):
	limit = _catalogue_page_limit()
	string = 'trakt_tv_most_favorited_%s_%s' % (page_no, limit)
	params = {'path': 'shows/favorited/daily/%s', 'params': {'genres': '-anime', 'limit': limit}, 'page_no': page_no}
	return lists_cache_object(get_trakt, string, params)

def trakt_tv_certifications(certification, page_no):
	limit = _catalogue_page_limit()
	string = 'trakt_tv_certifications_%s_%s_%s' % (certification, page_no, limit)
	params = {'path': 'shows/collected/all%s', 'params': {'genres': '-anime', 'certifications': certification, 'limit': limit}, 'page_no': page_no}
	return lists_cache_object(get_trakt, string, params)

def trakt_tv_search(query, page_no):
	limit = _catalogue_page_limit()
	def _process(dummy_arg):
		return call_trakt('search/show', params={'genres': '-anime', 'query': query, 'limit': limit}, with_auth=False, pagination=True, page_no=page_no)
	string = 'trakt_tv_search_%s_%s_%s' % (query, page_no, limit)
	return cache_object(_process, string, 'dummy_arg', False, 24)

def trakt_anime_trending(page_no):
	limit = _catalogue_page_limit()
	string = 'trakt_anime_trending_%s_%s' % (page_no, limit)
	params = {'path': 'shows/trending/%s', 'params': {'genres': 'anime', 'limit': limit}, 'page_no': page_no}
	return lists_cache_object(get_trakt, string, params)

def trakt_anime_trending_recent(page_no):
	current_year = get_datetime().year
	years = '%s-%s' % (str(current_year-1), str(current_year))
	limit = _catalogue_page_limit()
	string = 'trakt_anime_trending_recent_%s_%s' % (page_no, limit)
	params = {'path': 'shows/trending/%s', 'params': {'genres': 'anime', 'limit': limit, 'years': years}, 'page_no': page_no}
	return lists_cache_object(get_trakt, string, params)

def trakt_anime_most_watched(page_no):
	limit = _catalogue_page_limit()
	string = 'trakt_anime_most_watched_%s_%s' % (page_no, limit)
	params = {'path': 'shows/watched/daily/%s', 'params': {'genres': 'anime', 'limit': limit}, 'page_no': page_no}
	return lists_cache_object(get_trakt, string, params)

def trakt_anime_most_favorited(page_no):
	limit = _catalogue_page_limit()
	string = 'trakt_anime_most_favorited_%s_%s' % (page_no, limit)
	params = {'path': 'shows/favorited/daily/%s', 'params': {'genres': 'anime', 'limit': limit}, 'page_no': page_no}
	return lists_cache_object(get_trakt, string, params)

def trakt_anime_certifications(certification, page_no):
	limit = _catalogue_page_limit()
	string = 'trakt_anime_certifications_%s_%s_%s' % (certification, page_no, limit)
	params = {'path': 'shows/collected/all%s', 'params': {'certifications': certification, 'genres': 'anime', 'limit': limit}, 'page_no': page_no}
	return lists_cache_object(get_trakt, string, params)

def trakt_anime_search(query, page_no):
	limit = _catalogue_page_limit()
	def _process(dummy_arg):
		return call_trakt('search/show', params={'genres': 'anime', 'query': query, 'limit': limit}, with_auth=False, pagination=True, page_no=page_no)
	string = 'trakt_anime_search_%s_%s_%s' % (query, page_no, limit)
	return cache_object(_process, string, 'dummy_arg', False, 24)

def trakt_get_hidden_items(list_type):
	def _get_trakt_ids(item):
		results_append(get_trakt_tvshow_id(item['show']['ids']))
	def _process(params):
		data = get_trakt(params)
		threads = TaskPool().tasks(_get_trakt_ids, data, min(len(data), settings.max_threads()))
		[i.join() for i in threads]
		return results
	results = []
	results_append = results.append
	string = 'trakt_hidden_items_%s' % list_type
	params = {'path': 'users/hidden/%s', 'path_insert': list_type, 'params': {'type': 'show'}, 'with_auth': True, 'fetch_all': True}
	return trakt_cache.cache_trakt_object(_process, string, params)

def trakt_watched_status_mark(action, media, media_id, tvdb_id=0, season=None, episode=None, key='tmdb'):
	if action == 'mark_as_watched': url, result_key = 'sync/history', 'added'
	else: url, result_key = 'sync/history/remove', 'deleted'
	if media == 'movies':
		success_key = 'movies'
		data = {'movies': [{'ids': {key: media_id}}]}
	else:
		success_key = 'episodes'
		if media == 'episode': data = {'shows': [{'seasons': [{'episodes': [{'number': int(episode)}], 'number': int(season)}], 'ids': {key: media_id}}]}
		elif media =='shows': data = {'shows': [{'ids': {key: media_id}}]}
		else: data = {'shows': [{'ids': {key: media_id}, 'seasons': [{'number': int(season)}]}]}#season
	result = call_trakt(url, data=data)
	try: success = result[result_key][success_key] > 0
	except: success = False
	if not success:
		if media != 'movies' and tvdb_id != 0 and key != 'tvdb': return trakt_watched_status_mark(action, media, tvdb_id, 0, season, episode, 'tvdb')
		# Remove with 0 deleted = already unwatched on Trakt — not a failure.
		if action != 'mark_as_watched': return True
		# Add with 0 added = already watched (common after scrobble/stop at 90%) — not a failure
		# unless Trakt reports the ids as not_found.
		try:
			not_found = result.get('not_found') or {}
			if not any(not_found.get(k) for k in ('movies', 'shows', 'seasons', 'episodes')):
				return True
		except:
			pass
	return success

def _trakt_scrobble_payload(media_type, tmdb_id, percent, season=None, episode=None):
	progress = float(percent or 0)
	if media_type in ('movie', 'movies'):
		return {'movie': {'ids': {'tmdb': int(tmdb_id)}}, 'progress': progress}
	return {
		'show': {'ids': {'tmdb': int(tmdb_id)}},
		'episode': {'season': int(season), 'number': int(episode)},
		'progress': progress
	}

def trakt_scrobble(action, media_type, tmdb_id, percent=0, season=None, episode=None):
	"""Live Trakt scrobble (Playing now). Caller must honour trakt_official_status."""
	if not settings.trakt_user_active(): return
	path = {'start': 'scrobble/start', 'pause': 'scrobble/pause', 'stop': 'scrobble/stop'}.get(action)
	if not path: return
	try:
		call_trakt(path, data=_trakt_scrobble_payload(media_type, tmdb_id, percent, season, episode))
	except: pass

def trakt_progress(action, media, media_id, percent, season=None, episode=None, resume_id=None, refresh_trakt=False):
	if action == 'clear_progress':
		url = 'sync/playback/%s' % resume_id
		result = call_trakt(url, is_delete=True)
	else:
		trakt_scrobble('pause', media, media_id, percent, season, episode)
	if refresh_trakt: trakt_sync_activities()

def trakt_reset_scrobble(params):
	from modules.watched_status import reset_scrobble_target, progress_bookmark, erase_bookmark, notify_reset_scrobble
	target = reset_scrobble_target(params)
	if not target: return notify_reset_scrobble('unsupported')
	media_type, tmdb_id, season, episode = target
	try:
		bookmark = progress_bookmark(media_type, tmdb_id, season, episode, 1)
		if not bookmark: return notify_reset_scrobble('none')
		if media_type == 'movie': trakt_scrobble('stop', 'movie', tmdb_id, 0)
		else: trakt_scrobble('stop', 'episode', tmdb_id, 0, season, episode)
		resume_id = bookmark.get('resume_id')
		if resume_id:
			trakt_progress('clear_progress', media_type, tmdb_id, 0,
				season if media_type == 'episode' else None,
				episode if media_type == 'episode' else None, resume_id=resume_id)
		erase_bookmark(media_type, tmdb_id, season, episode, 'true', 1)
		trakt_sync_activities()
		notify_reset_scrobble('ok')
	except Exception as e:
		notify_reset_scrobble('failed', error=e, provider='Trakt', media_type=media_type, tmdb_id=tmdb_id)

def trakt_collection_lists(media_type, list_type=None):
	data = trakt_fetch_collection_watchlist('collection', media_type)
	if list_type == 'recent':
		data.sort(key=lambda k: k['collected_at'], reverse=True)
		data = data[:20]
	return data

def trakt_watchlist_lists(media_type, list_type=None):
	data = trakt_fetch_collection_watchlist('watchlist', media_type)
	if list_type == 'recent':
		data.sort(key=lambda k: k['collected_at'], reverse=True)
		data = data[:20]
	return data

def trakt_collection(media_type, dummy_arg):
	data = trakt_fetch_collection_watchlist('collection', media_type)
	return list_sort.sort_source(data, 'trakt.collection', media_type, 'trakt_sync')

def trakt_watchlist(media_type, dummy_arg):
	data = trakt_fetch_collection_watchlist('watchlist', media_type)
	if not settings.show_unaired_watchlist():
		current_date = get_datetime()
		str_format = '%Y-%m-%d' if media_type in ('movie', 'movies') else '%Y-%m-%dT%H:%M:%S.%fZ'
		data = [i for i in data if i.get('released', None) and js2date(i.get('released'), str_format, remove_time=True) <= current_date]
	return list_sort.sort_source(data, 'trakt.watchlist', media_type, 'trakt_watchlist')

def trakt_droplist(media_type, dummy_arg):
	"""TV shows in Trakt Dropped (users/hidden/dropped). Movies not supported."""
	if media_type in ('movie', 'movies'): return []
	ids = trakt_get_hidden_items('dropped') or []
	data = []
	for item in ids:
		try: tmdb_id = int(item)
		except: continue
		data.append({'media_ids': {'tmdb': tmdb_id, 'imdb': '', 'tvdb': ''}})
	return data

def trakt_fetch_collection_watchlist(list_type, media_type):
	def _process(params):
		data = get_trakt(params) or []
		if list_type == 'watchlist': data = [i for i in data if i['type'] == key]
		rows = [{'media_ids': {'tmdb': i[key]['ids'].get('tmdb', ''), 'imdb': i[key]['ids'].get('imdb', ''), 'tvdb': i[key]['ids'].get('tvdb', '')},
		'title': i[key]['title'], 'collected_at': i.get(collected_at), 'released': i[key].get(r_key) if i[key].get(r_key) else
		('2050-01-01' if media_type == 'movie' else '2050-01-01T01:00:00.000Z')} for i in data]
		if list_type == 'watchlist':
			for row, item in zip(rows, data):
				try: row['rank'] = int(item.get('rank') or 0)
				except (TypeError, ValueError): row['rank'] = 0
		return rows
	if media_type in ('movie', 'movies'): media_type, url_type = ('movie', 'movies')
	if media_type in ('show', 'shows', 'tvshow'): media_type, url_type = ('show', 'shows')
	key, r_key, string_insert = ('movie', 'released', 'movie') if media_type == 'movie' else ('show', 'first_aired', 'tvshow')
	collected_at = 'listed_at' if list_type == 'watchlist' else 'collected_at' if media_type == 'movie' else 'last_collected_at'
	# Watchlist key changed when rank was kept. Old _p250 rows have no rank.
	string = 'trakt_watchlist_%s_rank' % string_insert if list_type == 'watchlist' else 'trakt_%s_%s_p250' % (list_type, string_insert)
	path = 'sync/%s/%s'
	# Collection only needs ids, title, and collected_at. extended=full is a large
	# download for libraries of 1,000+ (Trakt #775 / Sinanju 1.1.2 fetch_all).
	# Watchlist keeps full so unaired filtering still has a release date.
	params = {'path': path, 'path_insert': (list_type, url_type), 'with_auth': True, 'fetch_all': True}
	if list_type == 'watchlist':
		params['params'] = {'extended': 'full'}
	return trakt_cache.cache_trakt_object(_process, string, params)

def _trakt_list_result_count(result, key):
	block = (result or {}).get(key) or {}
	if not isinstance(block, dict): return 0
	return sum(int(block.get(k) or 0) for k in ('movies', 'shows', 'seasons', 'episodes'))

def _clear_trakt_personal_list_cache():
	# last_activities often lags a list write, so trakt_sync_activities() can
	# return 'not needed' and leave the previous items on disk.
	trakt_cache.clear_trakt_list_data('my_lists')
	trakt_cache.clear_trakt_list_contents_data('my_lists')

def _refresh_trakt_list_container():
	_refresh_after_trakt_list_change('build_trakt_list', 'my_lists')

def _iso_now():
	return time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime())

# Match POV's default page size. Unpaginated lists at or under this redraw in
# place; larger ones stall on Shield if Container.Refresh rebuilds every row.
_UNPAGINATED_REFRESH_MAX = 100

def _unpaginated_list_small_enough_to_redraw():
	folder = unquote(kodi_utils.folder_path() or '')
	if 'build_movie_list' in folder: media, fav_media = 'movie', 'movies'
	elif 'build_tvshow_list' in folder: media, fav_media = 'tvshow', 'shows'
	else: return True
	if 'trakt_collection' in folder: cache_id = 'trakt_collection_%s_p250' % media
	elif 'trakt_watchlist' in folder: cache_id = 'trakt_watchlist_%s_rank' % media
	elif 'trakt_favorites' in folder: cache_id = 'trakt_favorites_%s_rank' % fav_media
	else: return True
	cached = trakt_cache.trakt_cache.get(cache_id)
	if not isinstance(cached, list): return True
	return len(cached) <= _UNPAGINATED_REFRESH_MAX

def _refresh_after_trakt_list_change(*path_keys):
	# Same split as mark watched: UpdateLibrary only on Home, widgets wait until
	# you leave Sinanju. An unpaginated Library over 100 items (POV's page
	# size) takes too long to redraw on Shield, so skip Container.Refresh.
	# Smaller unpaginated lists still refresh in place. #316
	on_list = kodi_utils.external() or any(kodi_utils.path_check(key) for key in path_keys if key)
	kodi_utils.mark_playback_widget_refresh()
	if on_list:
		if kodi_utils.external() or settings.paginate(False) or _unpaginated_list_small_enough_to_redraw():
			kodi_utils.container_refresh()
		else:
			kodi_utils.clear_plugin_dir_cache()
	if kodi_utils.home() or kodi_utils.external():
		kodi_utils.kodi_refresh()
	else:
		kodi_utils.schedule_widget_refresh(silent=True, defer_browsing=True)

def _patch_collection_watchlist_cache(list_type, data, action):
	if not isinstance(data, dict): return
	now = _iso_now()
	groups = (('movies', 'movie', '2050-01-01'), ('shows', 'tvshow', '2050-01-01T01:00:00.000Z'))
	for payload_key, media, fallback_released in groups:
		items = data.get(payload_key) or []
		if not items: continue
		cache_id = 'trakt_watchlist_%s_rank' % media if list_type == 'watchlist' else 'trakt_%s_%s_p250' % (list_type, media)
		cached = trakt_cache.trakt_cache.get(cache_id)
		if not isinstance(cached, list): continue
		changed = False
		for item in items:
			ids = (item or {}).get('ids') or {}
			tmdb_id, imdb_id, tvdb_id = ids.get('tmdb'), ids.get('imdb'), ids.get('tvdb')
			if action == 'remove':
				new_cached = [i for i in cached if not _trakt_media_ids_match(i.get('media_ids'), tmdb_id, imdb_id, tvdb_id)]
				if len(new_cached) != len(cached):
					cached, changed = new_cached, True
			else:
				if any(_trakt_media_ids_match(i.get('media_ids'), tmdb_id, imdb_id, tvdb_id) for i in cached):
					continue
				cached.append({
					'media_ids': {'tmdb': ids.get('tmdb', ''), 'imdb': ids.get('imdb', ''), 'tvdb': ids.get('tvdb', '')},
					'title': item.get('title') or '',
					'collected_at': now,
					'released': item.get('released') or item.get('first_aired') or fallback_released
				})
				changed = True
		if changed:
			trakt_cache.trakt_cache.set(cache_id, cached)

def _patch_favorites_cache(data, action):
	if not isinstance(data, dict): return
	groups = (('movies', 'movies'), ('shows', 'shows'))
	for payload_key, cache_media in groups:
		items = data.get(payload_key) or []
		if not items: continue
		cache_id = 'trakt_favorites_%s_rank' % cache_media
		cached = trakt_cache.trakt_cache.get(cache_id)
		if not isinstance(cached, list): continue
		changed = False
		for item in items:
			ids = (item or {}).get('ids') or {}
			tmdb_id, imdb_id, tvdb_id = ids.get('tmdb'), ids.get('imdb'), ids.get('tvdb')
			if action == 'remove':
				new_cached = [i for i in cached if not _trakt_media_ids_match(i.get('media_ids'), tmdb_id, imdb_id, tvdb_id)]
				if len(new_cached) != len(cached):
					cached, changed = new_cached, True
			else:
				if any(_trakt_media_ids_match(i.get('media_ids'), tmdb_id, imdb_id, tvdb_id) for i in cached):
					continue
				try: rank = int(item.get('rank') or 0)
				except (TypeError, ValueError): rank = 0
				cached.append({
					'media_ids': {'tmdb': ids.get('tmdb', ''), 'imdb': ids.get('imdb', ''), 'tvdb': ids.get('tvdb', '')},
					'title': item.get('title') or '',
					'collected_at': item.get('listed_at') or _iso_now(),
					'released': item.get('released') or item.get('first_aired') or '',
					'rank': rank,
				})
				changed = True
		if changed:
			trakt_cache.trakt_cache.set(cache_id, cached)

def _stamp_trakt_activities(list_type, data):
	# Keep last_activities in step with this local write so the next TraktMonitor
	# pass does not treat it as a remote change and wipe the patched cache.
	try:
		latest = trakt_get_activity()
	except:
		return
	if not trakt_cache.valid_trakt_activities(latest): return
	now = _iso_now()
	try:
		if list_type == 'favorites':
			latest['favorites'] = now
		elif list_type == 'collection' and isinstance(data, dict):
			if data.get('movies'): latest['movies']['collected_at'] = now
			if data.get('shows') and isinstance(latest.get('episodes'), dict): latest['episodes']['collected_at'] = now
		elif list_type == 'watchlist' and isinstance(data, dict):
			if data.get('movies'): latest['movies']['watchlisted_at'] = now
			if data.get('shows') and isinstance(latest.get('shows'), dict): latest['shows']['watchlisted_at'] = now
		trakt_cache.reset_activity(latest)
	except:
		pass

def _after_personal_sync_write(list_type, data, action, *path_keys):
	if list_type == 'favorites':
		_patch_favorites_cache(data, action)
	else:
		_patch_collection_watchlist_cache(list_type, data, action)
	_stamp_trakt_activities(list_type, data)
	_refresh_after_trakt_list_change(*path_keys)

def trakt_prefetch_personal_sync_lists():
	# After a sync that cleared collection/watchlist, refill from Trakt in the
	# service thread so the next list open is not a cold extended=full download.
	for list_type in ('collection', 'watchlist'):
		for media in ('movie', 'tvshow'):
			try: trakt_fetch_collection_watchlist(list_type, media)
			except: pass

def add_to_list(user, slug, data, list_name=None):
	result = call_trakt('/users/%s/lists/%s/items' % (user, slug), data=data)
	if not isinstance(result, dict): return kodi_utils.notify_error()
	if _trakt_list_result_count(result, 'existing') > 0: return kodi_utils.notify_already_in_list()
	if _trakt_list_result_count(result, 'added') == 0: return kodi_utils.notify_error()
	kodi_utils.notify_added_to(list_name)
	_clear_trakt_personal_list_cache()
	trakt_sync_activities()
	_refresh_trakt_list_container()
	return result

def remove_from_list(user, slug, data, list_name=None):
	result = call_trakt('/users/%s/lists/%s/items/remove' % (user, slug), data=data)
	if not result or _trakt_list_result_count(result, 'deleted') == 0:
		return kodi_utils.notify_not_in_list()
	kodi_utils.notify_removed_from(list_name)
	_clear_trakt_personal_list_cache()
	trakt_sync_activities()
	_refresh_trakt_list_container()
	return result

def _trakt_media_ids_match(ids, tmdb_id=None, imdb_id=None, tvdb_id=None):
	ids = ids or {}
	try:
		if tmdb_id not in (None, '', 'None') and ids.get('tmdb') not in (None, '', 'None') and int(ids['tmdb']) == int(tmdb_id):
			return True
	except: pass
	if imdb_id not in (None, '', 'None') and ids.get('imdb') and str(ids['imdb']) == str(imdb_id):
		return True
	try:
		if tvdb_id not in (None, '', 'None') and ids.get('tvdb') not in (None, '', 'None') and int(ids['tvdb']) == int(tvdb_id):
			return True
	except: pass
	return False

def trakt_item_in_sync_list(list_type, media_type, tmdb_id=None, imdb_id=None, tvdb_id=None):
	media = 'movie' if media_type in ('movie', 'movies') else 'show'
	try:
		data = trakt_fetch_collection_watchlist(list_type, media) or []
	except:
		return False
	return any(_trakt_media_ids_match(item.get('media_ids'), tmdb_id, imdb_id, tvdb_id) for item in data)

def trakt_item_in_favorites(media_type, tmdb_id=None, imdb_id=None, tvdb_id=None):
	media = 'movie' if media_type in ('movie', 'movies') else 'show'
	try:
		data = trakt_favorites(media, None) or []
	except:
		return False
	return any(_trakt_media_ids_match(item.get('media_ids'), tmdb_id, imdb_id, tvdb_id) for item in data)

def trakt_item_is_dropped(tmdb_id):
	try:
		return int(tmdb_id) in (trakt_get_hidden_items('dropped') or [])
	except:
		return False

def trakt_item_in_personal_list(user, slug, list_id, media_type, tmdb_id=None, imdb_id=None, tvdb_id=None, season=None, episode=None):
	try:
		contents = get_trakt_list_contents('my_lists', user, slug, True, list_id=list_id) or []
	except:
		return False
	want_episode = media_type in ('episode', 'episodes') and season is not None and episode is not None
	if want_episode:
		try: season, episode = int(season), int(episode)
		except: return False
		for item in contents:
			if (item.get('type') or item.get('media_type')) != 'episode': continue
			try:
				if int(item.get('season')) != season or int(item.get('episode')) != episode: continue
			except: continue
			if _trakt_media_ids_match(item.get('media_ids'), tmdb_id, imdb_id, tvdb_id):
				return True
		return False
	want_movie = media_type in ('movie', 'movies')
	for item in contents:
		item_type = item.get('type') or item.get('media_type')
		if want_movie:
			if item_type != 'movie': continue
			if _trakt_media_ids_match(item.get('media_ids'), tmdb_id, imdb_id, tvdb_id):
				return True
			continue
		if item_type == 'movie': continue
		if item_type in ('show', 'episode'):
			if _trakt_media_ids_match(item.get('media_ids'), tmdb_id, imdb_id, tvdb_id):
				return True
		elif item_type == 'season':
			try:
				if tmdb_id not in (None, '', 'None') and int(item.get('tmdb_id')) == int(tmdb_id):
					return True
			except: pass
	return False

def trakt_personal_lists_split_by_membership(media_type, tmdb_id=None, imdb_id=None, tvdb_id=None, season=None, episode=None):
	results = []
	results_append = results.append
	def _check(item):
		user = item['user']['ids']['slug']
		slug = item['ids']['slug']
		list_id = item['ids']['trakt']
		entry = {
			'name': item['name'],
			'display': '[B]PERSONAL:[/B] [I]%s[/I]' % item['name'].upper(),
			'user': user,
			'slug': slug,
			'list_type': 'my_lists',
			'list_id': list_id,
			'item_count': item.get('item_count', 0)
		}
		is_in = trakt_item_in_personal_list(user, slug, list_id, media_type, tmdb_id, imdb_id, tvdb_id, season, episode)
		results_append((entry, is_in))
	try:
		trakt_my_lists = trakt_get_lists('my_lists') or []
	except:
		return [], []
	if not trakt_my_lists: return [], []
	threads = TaskPool().tasks(_check, trakt_my_lists, min(len(trakt_my_lists), settings.max_threads()) or 1)
	[i.join() for i in threads]
	in_lists, out_lists = [], []
	for entry, is_in in results:
		(in_lists if is_in else out_lists).append(entry)
	in_lists.sort(key=lambda k: k['name'])
	out_lists.sort(key=lambda k: k['name'])
	return in_lists, out_lists

def select_trakt_personal_lists(lists):
	if not lists: return None
	list_items = [{'line1': '%s [I](x%02d)[/I]' % (item['display'], item.get('item_count', 0))} for item in lists]
	kwargs = {'items': json.dumps(list_items), 'heading': 'Select', 'narrow_window': 'true'}
	return kodi_utils.select_dialog(lists, **kwargs)

def add_to_watchlist(data):
	result = call_trakt('/sync/watchlist', data=data)
	if result['existing']['movies'] + result['existing']['shows'] > 0: return kodi_utils.notify_already_in_list()
	if result['added']['movies'] + result['added']['shows'] == 0: return kodi_utils.notify_error()
	kodi_utils.notify_success()
	_after_personal_sync_write('watchlist', data, 'add', 'trakt_watchlist')
	return result

def remove_from_watchlist(data):
	result = call_trakt('/sync/watchlist/remove', data=data)
	if not result or result.get('deleted', {}).get('movies', 0) + result.get('deleted', {}).get('shows', 0) == 0:
		return kodi_utils.notify_not_in_list()
	kodi_utils.notify_success()
	_after_personal_sync_write('watchlist', data, 'remove', 'trakt_watchlist')
	return result

def add_to_collection(data):
	result = call_trakt('/sync/collection', data=data)
	if result['existing']['movies'] + result['existing']['episodes'] > 0: return kodi_utils.notify_already_in_list()
	if result['added']['movies'] + result['added']['episodes'] == 0: return kodi_utils.notify_error()
	kodi_utils.notify_success()
	_after_personal_sync_write('collection', data, 'add', 'trakt_collection')
	return result

def remove_from_collection(data):
	result = call_trakt('/sync/collection/remove', data=data)
	if not result or result.get('deleted', {}).get('movies', 0) + result.get('deleted', {}).get('episodes', 0) == 0:
		return kodi_utils.notify_not_in_list()
	kodi_utils.notify_success()
	_after_personal_sync_write('collection', data, 'remove', 'trakt_collection')
	return result

def add_to_favorites(data):
	result = call_trakt('/sync/favorites', data=data)
	if not result: return kodi_utils.notify_error()
	if result.get('existing', {}).get('movies', 0) + result.get('existing', {}).get('shows', 0) > 0:
		return kodi_utils.notify_already_in_list()
	if result.get('added', {}).get('movies', 0) + result.get('added', {}).get('shows', 0) == 0:
		return kodi_utils.notify_error()
	kodi_utils.notify_success()
	_after_personal_sync_write('favorites', data, 'add', 'trakt_favorites')
	return result

def remove_from_favorites(data):
	result = call_trakt('/sync/favorites/remove', data=data)
	if not result or result.get('deleted', {}).get('movies', 0) + result.get('deleted', {}).get('shows', 0) == 0:
		return kodi_utils.notify_not_in_list()
	kodi_utils.notify_success()
	_after_personal_sync_write('favorites', data, 'remove', 'trakt_favorites')
	return result

def hide_unhide_progress_items(params):
	action, media_type, media_id, list_type = params['action'], params['media_type'], params['media_id'], params['section']
	media_type = 'movies' if media_type in ('movie', 'movies') else 'shows'
	is_drop = action == 'drop'
	url = 'users/hidden/%s' % list_type if is_drop else 'users/hidden/%s/remove' % list_type
	data = {media_type: [{'ids': {'tmdb': media_id}}]}
	result = call_trakt(url, data=data)
	if not isinstance(result, dict):
		return kodi_utils.notify_error()
	added = int((result.get('added') or {}).get(media_type, 0) or 0)
	existing = int((result.get('existing') or {}).get(media_type, 0) or 0)
	deleted = int((result.get('deleted') or {}).get(media_type, 0) or 0)
	ok = (added > 0 or existing > 0) if is_drop else deleted > 0
	if not ok:
		# Count shape unknown / already in desired state — confirm via fresh Dropped membership.
		trakt_cache.clear_trakt_hidden_data(list_type)
		try:
			mid = int(media_id)
			hidden = set(trakt_get_hidden_items(list_type) or [])
			ok = mid in hidden if is_drop else mid not in hidden
		except:
			ok = False
	if not ok:
		return kodi_utils.notify_error()
	trakt_sync_activities()
	# Always refresh the current list (Next Episodes, Dropped, etc.).
	kodi_utils.mark_playback_widget_refresh()
	kodi_utils.container_refresh()
	if kodi_utils.home() or kodi_utils.external():
		kodi_utils.kodi_refresh()
	else:
		kodi_utils.schedule_widget_refresh(silent=True, defer_browsing=True)
	if is_drop: kodi_utils.notification('Dropped from Trakt Progress', 3000)
	else: kodi_utils.notification('Removed from Trakt Dropped', 3000)

_TRAKT_LIST_ID_URL = re.compile(r'(?:https?://)?(?:www\.)?trakt\.tv/lists/(\d+)\b', re.I)
_TRAKT_USER_LIST_URL = re.compile(r'(?:https?://)?(?:www\.)?trakt\.tv/users/([^/?#]+)/lists/([^/?#]+)', re.I)
_TRAKT_USER_PAGE_URL = re.compile(r'(?:https?://)?(?:www\.)?trakt\.tv/users/([^/?#]+)(?:/lists)?/?$', re.I)
_TRAKT_USER_LIST_SHORT = re.compile(r'^([^/\s]+)/lists/([^/?#]+)$', re.I)
_TRAKT_USER_LISTS_SHORT = re.compile(r'^([^/\s]+)/lists/?$', re.I)
_TRAKT_USERNAME_ONLY = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$')
_TRAKT_USERNAME_SKIP = frozenset(('me', 'likes', 'hidden', 'settings', 'lists'))

def _trakt_clean_list_part(value):
	value = unquote((value or '').strip())
	return value.split('?')[0].split('#')[0].rstrip('/')

def _trakt_prep_list_query(query):
	return unquote((query or '').strip()).strip().strip('/')

def _trakt_as_search_rows(lists):
	rows = []
	for item in lists or []:
		if isinstance(item, dict) and (item.get('ids') or {}).get('trakt'):
			rows.append({'type': 'list', 'list': item, 'id_lookup': True})
	rows.sort(key=lambda i: ((i.get('list') or {}).get('name') or '').lower())
	return rows

def _trakt_lists_for_user(username):
	username = _trakt_clean_list_part(username)
	if not username or username.isdigit() or username.lower() in _TRAKT_USERNAME_SKIP:
		return []
	params = {'path': 'users/%s/lists', 'path_insert': quote(username, safe='-._~'), 'with_auth': False, 'fetch_all': True}
	data = get_trakt(params)
	return data if isinstance(data, list) else []

def trakt_resolve_list_query(query):
	"""Parse a Trakt list ID or URL. Returns (is_lookup, list_dict_or_None)."""
	query = _trakt_prep_list_query(query)
	if not query: return False, None
	list_id, user, slug = None, None, None
	match = _TRAKT_LIST_ID_URL.search(query)
	if match:
		list_id = match.group(1)
	else:
		match = _TRAKT_USER_LIST_URL.search(query)
		if match:
			user, slug = _trakt_clean_list_part(match.group(1)), _trakt_clean_list_part(match.group(2))
		else:
			match = _TRAKT_USER_LIST_SHORT.match(query)
			if match:
				user, slug = _trakt_clean_list_part(match.group(1)), _trakt_clean_list_part(match.group(2))
			elif query.isdigit():
				list_id = query
			else:
				return False, None
	if list_id:
		data = call_trakt('lists/%s' % list_id, with_auth=False)
	else:
		if not user or not slug: return True, None
		data = call_trakt('users/%s/lists/%s' % (quote(user, safe='-._~'), quote(slug, safe='-._~')), with_auth=False)
	if isinstance(data, list) and data: data = data[0]
	if isinstance(data, dict) and (data.get('ids') or {}).get('trakt'):
		return True, data
	return True, None

def trakt_search_lists(search_title, page_no):
	query = _trakt_prep_list_query(search_title)
	is_lookup, resolved = trakt_resolve_list_query(query)
	if is_lookup:
		if resolved:
			return ([{'type': 'list', 'list': resolved, 'id_lookup': True}], 1)
		# Bare numeric miss still falls through to name search; URLs stay a single lookup.
		if not query.isdigit():
			return ([], 1)
	user = None
	match = _TRAKT_USER_PAGE_URL.search(query)
	if match: user = _trakt_clean_list_part(match.group(1))
	else:
		match = _TRAKT_USER_LISTS_SHORT.match(query)
		if match and '.' not in match.group(1): user = _trakt_clean_list_part(match.group(1))
	if user:
		return (_trakt_as_search_rows(_trakt_lists_for_user(user)), 1)
	if _TRAKT_USERNAME_ONLY.match(query) and query.lower() not in _TRAKT_USERNAME_SKIP:
		rows = _trakt_as_search_rows(_trakt_lists_for_user(query))
		if rows: return (rows, 1)
	def _process(dummy_arg):
		return call_trakt('search', params={'type': 'list', 'fields': 'name,description', 'query': query, 'limit': 50}, with_auth=False, pagination=True, page_no=page_no)
	string = 'trakt_search_lists_%s_%s' % (query, page_no)
	return cache_object(_process, string, 'dummy_arg', False, 4)

def trakt_favorites(media_type, dummy_arg):
	def _process(params):
		rows = []
		for item in get_trakt(params) or []:
			if not isinstance(item, dict): continue
			node = item.get(item.get('type')) or {}
			ids = node.get('ids') or {}
			try: rank = int(item.get('rank') or 0)
			except (TypeError, ValueError): rank = 0
			rows.append({
				'media_ids': {'tmdb': ids.get('tmdb', ''), 'imdb': ids.get('imdb', ''), 'tvdb': ids.get('tvdb', '')},
				'title': node.get('title') or '',
				'collected_at': item.get('listed_at') or '',
				'released': node.get('released') or node.get('first_aired') or '',
				'rank': rank,
			})
		return rows
	media_type = 'movies' if media_type in ('movie', 'movies') else 'shows'
	# Old rows kept ids only and were fetched in title order. Rank needs a new cache row.
	string = 'trakt_favorites_%s_rank' % media_type
	params = {'path': 'users/me/favorites/%s/%s', 'path_insert': (media_type, 'rank'), 'params': {'extended': 'full'}, 'with_auth': True, 'fetch_all': True}
	data = trakt_cache.cache_trakt_object(_process, string, params) or []
	# Title stays the order until a custom sort. Favourites never followed the movie/TV default.
	return list_sort.sort_source(data, 'trakt.favorites:%s' % media_type, None, 'trakt_favorites', fallback='title:asc')

def trakt_rated(media_type, dummy_arg=None):
	"""Titles the signed-in user has rated (1–10). Movies and shows only."""
	media_type = 'movies' if media_type in ('movie', 'movies') else 'shows'
	def _process(params):
		rows = []
		for item in get_trakt(params) or []:
			if not isinstance(item, dict): continue
			node = item.get(item.get('type')) or item.get('movie') or item.get('show') or {}
			ids = node.get('ids') or {}
			if not ids.get('tmdb') and not ids.get('imdb'): continue
			rows.append({
				'media_ids': {'tmdb': ids.get('tmdb', ''), 'imdb': ids.get('imdb', ''), 'tvdb': ids.get('tvdb', '')},
				'title': node.get('title') or '',
				'date_added': item.get('rated_at') or '',
				'released': node.get('released') or str(node.get('year') or ''),
				'rating': item.get('rating'),
			})
		return rows
	string = 'trakt_rated_%s' % media_type
	params = {'path': 'sync/ratings/%s', 'path_insert': media_type, 'with_auth': True, 'fetch_all': True}
	sorted_rows = list_sort.sort_user_list(
		trakt_cache.cache_trakt_object(_process, string, params) or [],
		'trakt.rated:%s' % media_type, 'trakt_rated', 'rating:desc') or []
	try:
		head = ' | '.join('%s:%s' % (i.get('rating'), i.get('title') or '') for i in sorted_rows[:8])
		kodi_utils.logger('Trakt', 'rated %s first=%s' % (media_type, head))
	except: pass
	return sorted_rows

def trakt_lists_with_media(media_type, imdb_id):
	def _normalize(item, is_official=False):
		if (item.get('item_count') or 0) == 0: return None
		ids = item.get('ids') or {}
		if ids.get('slug') in ('', 'None', None) and ids.get('trakt') in (None, '', 0, '0'): return None
		official = is_official or item.get('type') == 'official'
		if not official and item.get('privacy') != 'public': return None
		user = item.get('user') or {}
		user_slug = (user.get('ids') or {}).get('slug') or user.get('username') or ''
		if official: user_slug = 'Trakt Official'
		elif not user_slug: return None
		row = dict(item)
		row['type'] = 'official' if official else (row.get('type') or 'personal')
		row['user'] = {'ids': {'slug': user_slug}, 'username': user.get('username') or user_slug}
		return row
	def _process(foo):
		list_query = {'params': {'limit': 100}, 'pagination': False}
		personal = get_trakt(dict(list_query, path='%s/%s/lists/personal', path_insert=(media_type, imdb_id)))
		official = get_trakt(dict(list_query, path='%s/%s/lists/official', path_insert=(media_type, imdb_id)))
		seen, result = set(), []
		for is_official, payload in ((True, official), (False, personal)):
			for item in payload or []:
				row = _normalize(item, is_official=is_official)
				if not row: continue
				key = (row.get('ids') or {}).get('trakt') or (row.get('ids') or {}).get('slug')
				if key in seen: continue
				seen.add(key)
				result.append(row)
		return [kodi_utils.remove_keys(i, media_removals) for i in result]
	media_removals = ('privacy', 'share_link', 'display_numbers', 'allow_comments', 'sort_by', 'sort_how', 'created_at', 'updated_at', 'comment_count')
	media_type = 'movies' if media_type in ('movie', 'movies') else 'shows'
	string = 'trakt_lists_with_media_v3_%s' % imdb_id
	return cache_object(_process, string, 'foo', False, 168)

def _list_owner_is_me(user):
	if not settings.trakt_user_active():
		return False
	me = (_trakt_setting('trakt.user') or '').strip().lower()
	owner = str(user or '').strip().lower()
	return bool(me) and owner in (me, 'me')


def get_trakt_list_contents(list_type, user, slug, with_auth, list_id=None, skip_sort=False):
	# skip_sort is the random builders' flag: they reshuffle the payload themselves, so resolving
	# and applying a sort first is wasted work. Everything else takes the list's own ordering.
	# There is deliberately no caller-supplied sort: the ordering comes from the payload headers
	# below and from the stored override, never from an argument. A parameter that could select a
	# different `method` is what let two callers write two shapes into one cache key.
	# Always ask for the sort headers. The disk cache key below does not encode `method`, so a row
	# written by one caller is read back by all of them.
	method = 'sort_by_headers'
	# My Lists sends a token. Liked / User Lists / numeric list id did not — Trakt 403s private
	# lists on that anonymous GET even when the same account is authorised.
	if not with_auth and (list_type == 'my_lists' or _list_owner_is_me(user)):
		with_auth = True
	if list_type == 'my_lists':
		string = 'trakt_list_contents_%s_%s_%s' % (list_type, user, slug)
		params = {'path': 'users/%s/lists/%s/items', 'path_insert': (user, slug), 'params': {'extended': 'full'}, 'method': method, 'with_auth': with_auth, 'fetch_all': True}
	elif user == 'Trakt Official':
		key = list_id if list_id not in (None, '', 'None') else slug
		string = 'trakt_list_contents_%s_%s' % (list_type, key)
		params = {'path': 'lists/%s/items', 'path_insert': key, 'params': {'extended': 'full'}, 'method': method, 'fetch_all': True}
	elif list_id is not None:
		string = 'trakt_list_contents_%s_%s' % (list_type, list_id)
		params = {'path': 'users/%s/lists/%s/items', 'path_insert': (user, list_id), 'params': {'extended': 'full'}, 'method': method, 'with_auth': with_auth, 'fetch_all': True}
	else:
		string = 'trakt_list_contents_%s_%s_%s' % (list_type, user, slug)
		params = {'path': 'users/%s/lists/%s/items', 'path_insert': (user, slug), 'params': {'extended': 'full'}, 'method': method, 'with_auth': with_auth, 'fetch_all': True}
	data = trakt_cache.cache_trakt_object(get_trakt, string, params) or []
	# The list's declared order, as recorded in the cached row. 'default' is the standing-in value
	# for a legacy bare-list row that carries no headers at all.
	sort_by, sort_how = 'default', 'default'
	# Unwrapped unconditionally, including when skip_sort is set: a cache row left behind by an
	# older build, or by any caller at all, must never reach the enumerate() below as a dict.
	if isinstance(data, dict):
		sort_by, sort_how = data.get('sort_by', sort_by), data.get('sort_how', sort_how)
		data = data.get('data') or []
	elif not isinstance(data, list): data = []
	if not skip_sort:
		# Guarded per item, like the extraction loop below: a season or episode row that is missing
		# 'show' is one bad row, and it must cost that row its retitling, not the whole list render.
		for i in data:
			try:
				if i['type'] == 'season': i['season']['title'] = '%s - %s' % (i['show']['title'], i['season']['title'])
				elif i['type'] == 'episode': i['episode']['title'] = '%s - %s' % (i['show']['title'], i['episode']['title'])
				else: pass
			except: pass
		# The payload sort is the ordering this list already had, so it is what a list with no stored
		# override must keep - resolving to DEFAULT_SPEC here would retitle-sort every user list
		# belonging to anyone who never opened "Set Custom Sort", with no row left to migrate.
		payload_spec = list_sort.trakt_list_fallback(sort_by, sort_how)
		data = list_sort.sort_source(data, 'trakt.list:%s' % list_id, None, 'trakt_list', fallback=payload_spec) if list_id is not None \
			else list_sort.apply(data, list_sort.parse_spec(payload_spec), list_sort.TRAKT_LIST, settings.ignore_articles())
	results = []
	results_append = results.append
	for c, i in enumerate(data):
		try:
			_type = i['type']
			if _type in ('movie', 'show'):
				r_key = 'released' if _type == 'movie' else 'first_aired'
				data = {'media_ids': i[_type]['ids'], 'title': i[_type]['title'], 'type': _type, 'order': c, 'released': i[_type][r_key], 'media_type': _type}
			elif _type == 'season':
				data = {'tmdb_id': i['show']['ids']['tmdb'], 'season': i[_type]['number'], 'type': _type, 'custom_order': c}
			elif _type == 'episode':
				data = {'media_ids': i['show']['ids'], 'title': i['show']['title'], 'type': _type,
						'season': i[_type]['season'], 'episode': i[_type]['number'], 'custom_order': c}
			results_append(data)
		except: pass
	return results

def trakt_get_lists(list_type, page_no='1'):
	if list_type in ('trending', 'popular'):
		string = 'trakt_%s_user_lists_%s' % (list_type, page_no)
		params = {'path': 'lists/%s', 'path_insert': list_type, 'params': {'limit': 50}, 'page_no': page_no}
		return cache_object(get_trakt, string, params, False)
	else:
		if list_type == 'my_lists': string, path = 'trakt_my_lists', 'users/me/lists%s'
		elif list_type == 'liked_lists': string, path = 'trakt_liked_lists', 'users/likes/lists%s'
		params = {'path': path, 'with_auth': True, 'fetch_all': True}
		return trakt_cache.cache_trakt_object(get_trakt, string, params)

def get_trakt_list_selection(included_lists):
	def default_lists():
		return [
		{'name': 'Movies Library', 'display': '[B][I]MOVIES LIBRARY [/I][/B]', 'user': 'Collection', 'slug': 'Collection', 'list_type': 'collection', 'media_type': 'movie'},
		{'name': 'TV Show Library', 'display': '[B][I]TV SHOW LIBRARY [/I][/B]', 'user': 'Collection', 'slug': 'Collection', 'list_type': 'collection', 'media_type': 'show'},
		{'name': 'Movies Watchlist', 'display': '[B][I]MOVIES WATCHLIST [/I][/B]',  'user': 'Watchlist', 'slug': 'Watchlist', 'list_type': 'watchlist', 'media_type': 'movie'},
		{'name': 'TV Show Watchlist', 'display': '[B][I]TV SHOW WATCHLIST [/I][/B]',  'user': 'Watchlist', 'slug': 'Watchlist', 'list_type': 'watchlist', 'media_type': 'show'}
		]
	def personal_lists():
		trakt_my_lists = trakt_get_lists('my_lists')
		_lists = [{'name': item['name'], 'display': '[B]PERSONAL:[/B] [I]%s[/I]' % item['name'].upper(), 'user': item['user']['ids']['slug'],
			'slug': item['ids']['slug'], 'list_type': 'my_lists', 'list_id': item['ids']['trakt'], 'item_count': item['item_count']} for item in trakt_my_lists]
		_lists.sort(key=lambda k: k['name'])
		return _lists
	def liked_lists():
		trakt_liked_lists = trakt_get_lists('liked_lists')
		_lists = []
		for item in trakt_liked_lists:
			lst = item['list']
			user = ((lst.get('user') or {}).get('ids') or {}).get('slug')
			if lst.get('type') == 'official': user = 'Trakt Official'
			_lists.append({'name': lst['name'], 'display': '[B]LIKED:[/B] [I]%s[/I]' % lst['name'].upper(), 'user': user,
				'slug': lst['ids']['slug'], 'list_type': 'liked_lists', 'list_id': lst['ids']['trakt'], 'item_count': lst['item_count']})
		_lists.sort(key=lambda k: (k['display']))
		return _lists
	list_dict = {'default': default_lists, 'personal': personal_lists, 'liked': liked_lists}
	used_lists = []
	for list_type in included_lists: used_lists.extend(list_dict[list_type]())
	list_items = [{'line1': '%s%s' % (item['display'],  ' [I](x%02d)[/I]' % item['item_count'] if 'item_count' in item else '')} for item in used_lists]
	kwargs = {'items': json.dumps(list_items), 'heading': 'Select', 'narrow_window': 'true'}
	selection = kodi_utils.select_dialog(used_lists, **kwargs)
	if selection == None: return None
	return selection

def make_new_trakt_list(params):
	params = params or {}
	external_creation = params.get('external_creation', 'false') == 'true'
	list_title = kodi_utils.kodi_dialog().input('Please Choose a Name for the New Trakt List')
	if not list_title:
		kodi_utils.notification(kodi_utils.LIST_CREATE_CANCELLED, 3000)
		return None
	list_name = unquote(list_title)
	result = call_trakt('users/me/lists', data={'name': list_name, 'privacy': 'private', 'allow_comments': False})
	ids = (result or {}).get('ids') if isinstance(result, dict) else {}
	slug = (ids or {}).get('slug')
	if not slug:
		kodi_utils.notification(kodi_utils.LIST_CREATE_ERROR, 3000)
		return None
	user = ((result.get('user') or {}).get('ids') or {}).get('slug') or 'me'
	trakt_sync_activities()
	if not external_creation:
		kodi_utils.notify_success()
		kodi_utils.kodi_refresh()
	return {'user': user, 'slug': slug, 'name': result.get('name') or list_name}

def delete_trakt_list(params):
	user = params['user']
	list_slug = params['list_slug']
	if not kodi_utils.confirm_dialog(): return
	url = 'users/%s/lists/%s' % (user, list_slug)
	call_trakt(url, is_delete=True)
	trakt_sync_activities()
	kodi_utils.notification('Success', 3000)
	kodi_utils.kodi_refresh()

def _trakt_like_list_id(list_id):
	if list_id in (None, '', 'None', 0, '0'): return None
	return list_id

def trakt_like_a_list(params):
	if not settings.trakt_user_active():
		kodi_utils.notification('Trakt account not authorised', 3000)
		return False
	user, list_slug, list_id = params.get('user'), params.get('list_slug'), _trakt_like_list_id(params.get('list_id'))
	refresh = params.get('refresh', 'true') == 'true'
	try:
		# Official lists have no user slug that works with /users/{user}/lists/{slug}/like.
		if list_id is not None: call_trakt('/lists/%s/like' % list_id, method='post')
		elif user and user != 'Trakt Official' and list_slug:
			call_trakt('/users/%s/lists/%s/like' % (user, list_slug), method='post')
		else:
			kodi_utils.notification('Error', 3000)
			return False
		kodi_utils.notification('Success - Trakt List Liked', 3000)
		trakt_sync_activities()
		if refresh: kodi_utils.kodi_refresh()
		return True
	except:
		kodi_utils.notification('Error', 3000)
		return False

def trakt_unlike_a_list(params):
	if not settings.trakt_user_active():
		kodi_utils.notification('Trakt account not authorised', 3000)
		return False
	user, list_slug, list_id = params.get('user'), params.get('list_slug'), _trakt_like_list_id(params.get('list_id'))
	refresh = params.get('refresh', 'true') == 'true'
	try:
		if list_id is not None: call_trakt('/lists/%s/like' % list_id, method='delete')
		elif user and user != 'Trakt Official' and list_slug:
			call_trakt('/users/%s/lists/%s/like' % (user, list_slug), method='delete')
		else:
			kodi_utils.notification('Error', 3000)
			return False
		kodi_utils.notification('Success - Trakt List Unliked', 3000)
		trakt_sync_activities()
		if refresh: kodi_utils.kodi_refresh()
		return True
	except:
		kodi_utils.notification('Error', 3000)
		return False

def get_trakt_movie_id(item):
	if item['tmdb']: return item['tmdb']
	tmdb_id = None
	api_key = settings.tmdb_api_key()
	if item['imdb']:
		try:
			meta = movie_meta_external_id('imdb_id', item['imdb'], api_key)
			tmdb_id = meta['id']
		except: pass
	return tmdb_id

def get_trakt_tvshow_id(item):
	if item['tmdb']: return item['tmdb']
	tmdb_id = None
	api_key = settings.tmdb_api_key()
	if item['imdb']:
		try: 
			meta = tvshow_meta_external_id('imdb_id', item['imdb'], api_key)
			tmdb_id = meta['id']
		except: tmdb_id = None
	if not tmdb_id:
		if item['tvdb']:
			try: 
				meta = tvshow_meta_external_id('tvdb_id', item['tvdb'], api_key)
				tmdb_id = meta['id']
			except: tmdb_id = None
	return tmdb_id

def trakt_indicators_movies(progress=None):
	tick = lambda: None
	def _process(item):
		try:
			movie = item['movie']
			tmdb_id = get_trakt_movie_id(movie['ids'])
			if not tmdb_id: return
			insert_append(('movie', tmdb_id, '', '', item['last_watched_at'], movie['title']))
		except: pass
		finally: tick()
	try:
		insert_list = []
		insert_append = insert_list.append
		params = {'path': 'sync/watched/movies%s', 'with_auth': True, 'fetch_all': True,
			'progress': progress, 'progress_label': 'Watched movies', 'progress_span': (12, 28)}
		result = get_trakt(params)
		if not isinstance(result, list): return False
		tick = kodi_utils.sync_progress_counter(progress, 'Watched movies', 28, 42, len(result))
		threads = TaskPool().tasks(_process, result, min(len(result), settings.max_threads()))
		[i.join() for i in threads]
		trakt_cache.trakt_watched_cache.set_bulk_movie_watched(insert_list)
		return True
	except: return False

def trakt_indicators_tv(progress=None):
	tick = lambda: None
	def _process(item):
		try:
			reset_at = item.get('reset_at', None)
			if reset_at: reset_at = js2date(reset_at, '%Y-%m-%dT%H:%M:%S.%fZ')
			show = item['show']
			seasons = item.get('seasons') or []
			title = show['title']
			tmdb_id = get_trakt_tvshow_id(show['ids'])
			if not tmdb_id or not seasons: return
			for s in seasons:
				season_no, episodes = s['number'], s['episodes']
				for e in episodes:
					last_watched_at = e['last_watched_at']
					if reset_at and reset_at > js2date(last_watched_at, '%Y-%m-%dT%H:%M:%S.%fZ'): continue
					insert_append(('episode', tmdb_id, season_no, e['number'], last_watched_at, title))
		except: pass
		finally: tick()
	try:
		insert_list = []
		insert_append = insert_list.append
		params = {'path': 'sync/watched/shows%s', 'params': {'extended': TRAKT_WATCHED_SHOWS_EXTENDED}, 'with_auth': True, 'fetch_all': True,
			'progress': progress, 'progress_label': 'Watched shows', 'progress_span': (42, 62)}
		result = get_trakt(params)
		if not isinstance(result, list): return False
		with_seasons = sum(1 for i in result if i.get('seasons'))
		kodi_utils.logger('Trakt', 'watched shows %s, %s with seasons' % (len(result), with_seasons))
		tick = kodi_utils.sync_progress_counter(progress, 'Watched shows', 62, 80, len(result))
		threads = TaskPool().tasks(_process, result, min(len(result), settings.max_threads()))
		[i.join() for i in threads]
		# A list of shows and no extracted episodes means the season breakdown
		# was missing. Do not replace the local episode ticks with nothing.
		if result and not insert_list:
			kodi_utils.logger('Trakt', 'watched shows had no season episodes — keeping local ticks')
			return False
		trakt_cache.trakt_watched_cache.set_bulk_tvshow_watched(insert_list)
		return True
	except: return False

def trakt_playback_progress(progress=None):
	params = {'path': 'sync/playback%s', 'with_auth': True, 'fetch_all': True,
		'progress': progress, 'progress_label': 'In progress', 'progress_span': (82, 98)}
	result = get_trakt(params)
	if not isinstance(result, list): return None
	return result

def trakt_comments(media_type, imdb_id):
	def _process(foo):
		data = get_trakt(params)
		for count, item in enumerate(data, 1):
			try:
				rating = '%s/10 - ' % item['user_rating'] if item['user_rating'] else ''
				comment = template % \
				(count, rating, item['user']['username'].upper(), js2date(item['created_at'], date_format, True).strftime('%d %B %Y'), replace_html_codes(item['comment']))
				if item['spoiler']: comment = spoiler_template + comment
				all_comments_append(comment)
			except: pass
		return all_comments
	all_comments = []
	all_comments_append = all_comments.append
	template, spoiler_template, date_format = '[B]%02d. [I]%s%s - %s[/I][/B][CR][CR]%s', '[B][COLOR red][CONTAINS SPOILERS][/COLOR][CR][/B]', '%Y-%m-%dT%H:%M:%S.000Z'
	media_type = 'movies' if media_type in ('movie', 'movies') else 'shows'
	string = 'trakt_comments_%s %s' % (media_type, imdb_id)
	params = {'path': '%s/%s/comments', 'path_insert': (media_type, imdb_id), 'params': {'sort': 'likes'}, 'fetch_all': True}
	return cache_object(_process, string, 'foo', False, 168)

def trakt_progress_movies(progress_info):
	if progress_info is None: return False
	def _process(item):
		tmdb_id = get_trakt_movie_id(item['movie']['ids'])
		if not tmdb_id: return
		obj = ('movie', str(tmdb_id), '', '', str(round(item['progress'], 1)), 0, item['paused_at'], item['id'], item['movie']['title'])
		insert_append(obj)
	insert_list = []
	insert_append = insert_list.append
	progress_items = [i for i in progress_info  if i['type'] == 'movie' and i['progress'] > 1]
	# Always replace local snapshot — empty remote must clear stale resume_id=0 rows.
	if not progress_items:
		trakt_cache.trakt_watched_cache.set_bulk_movie_progress([])
		return True
	threads = TaskPool().tasks(_process, progress_items, min(len(progress_items), settings.max_threads()))
	[i.join() for i in threads]
	trakt_cache.trakt_watched_cache.set_bulk_movie_progress(insert_list)
	return True

def trakt_progress_tv(progress_info):
	if progress_info is None: return False
	def _process_tmdb_ids(item):
		tmdb_id = get_trakt_tvshow_id(item['ids'])
		tmdb_list_append((tmdb_id, item['title']))
	def _process():
		for item in tmdb_list:
			try:
				tmdb_id = item[0]
				if not tmdb_id: continue
				title = item[1]
				for p_item in progress_items:
					if p_item['show']['title'] == title:
						season = p_item['episode']['season']
						if season > 0: yield ('episode', str(tmdb_id), season, p_item['episode']['number'], str(round(p_item['progress'], 1)),
												0, p_item['paused_at'], p_item['id'], p_item['show']['title'])
			except: pass
	tmdb_list = []
	tmdb_list_append = tmdb_list.append
	progress_items = [i for i in progress_info if i['type'] == 'episode' and i['progress'] > 1]
	if not progress_items:
		trakt_cache.trakt_watched_cache.set_bulk_tvshow_progress([])
		return True
	all_shows = [i['show'] for i in progress_items]
	all_shows = [i for n, i in enumerate(all_shows) if not i in all_shows[n + 1:]] # remove duplicates
	threads = TaskPool().tasks(_process_tmdb_ids, all_shows, min(len(all_shows), settings.max_threads()))
	[i.join() for i in threads]
	insert_list = list(_process())
	trakt_cache.trakt_watched_cache.set_bulk_tvshow_progress(insert_list)
	return True

def trakt_official_status(media_type):
	if not kodi_utils.addon_installed('script.trakt'): return True
	if not kodi_utils.addon_enabled('script.trakt'): return True
	trakt_addon = kodi_utils.addon('script.trakt')
	try: authorization = trakt_addon.getSetting('authorization')
	except: authorization = ''
	if authorization == '': return True
	try: exclude_http = trakt_addon.getSetting('ExcludeHTTP')
	except: exclude_http = ''
	if exclude_http in ('true', ''): return True
	media_setting = 'scrobble_movie' if media_type in ('movie', 'movies') else 'scrobble_episode'
	try: scrobble = trakt_addon.getSetting(media_setting)
	except: scrobble = ''
	if scrobble in ('false', ''): return True
	return False

def trakt_get_my_calendar(recently_aired, current_date):
	def _process(dummy):
		data = get_trakt(params)
		data = [{'sort_title': '%s s%s e%s' % (i['show']['title'], str(i['episode']['season']).zfill(2), str(i['episode']['number']).zfill(2)),
				'media_ids': i['show']['ids'], 'season': i['episode']['season'], 'episode': i['episode']['number'], 'first_aired': i['first_aired']} \
									for i in data if i['episode']['season'] > 0]
		data = [i for n, i in enumerate(data) if i not in data[n + 1:]] # remove duplicates
		return data
	start, finish = trakt_calendar_days(recently_aired, current_date)
	string = 'trakt_get_my_calendar_%s_%s' % (start, finish)
	params = {'path': 'calendars/my/shows/%s/%s', 'path_insert': (start, finish), 'with_auth': True, 'fetch_all': True}
	return trakt_cache.cache_trakt_object(_process, string, params)

def trakt_calendar_personal(page_no=None):
	"""Signed-in movie releases for titles on the user's watched / collected / watchlist."""
	from modules.utils import get_datetime
	def _process(dummy):
		rows, seen = [], set()
		for item in get_trakt(params) or []:
			if not isinstance(item, dict): continue
			movie = item.get('movie') or {}
			ids = movie.get('ids') or {}
			if not ids.get('tmdb') and not ids.get('imdb'): continue
			key = ids.get('tmdb') or ids.get('imdb')
			if key in seen: continue
			seen.add(key)
			rows.append({
				'media_ids': {'tmdb': ids.get('tmdb', ''), 'imdb': ids.get('imdb', ''), 'tvdb': ids.get('tvdb', '')},
				'release_date': str(item.get('released') or '')[:10],
			})
		newest_first = settings.calendar_sort_order() == 0
		rows.sort(key=lambda i: i.get('release_date') or '', reverse=newest_first)
		return rows
	start, finish = trakt_calendar_days(False, get_datetime())
	try: days = min(max(int(finish), 1), 33)
	except Exception: days = 33
	string = 'trakt_movie_calendar_%s_%s' % (start, days)
	params = {'path': 'calendars/my/movies/%s/%s', 'path_insert': (start, days), 'with_auth': True, 'fetch_all': True}
	return trakt_cache.cache_trakt_object(_process, string, params)

def _trakt_public_calendar_cap(rows, date_key):
	try:
		max_items = settings.public_calendar_max_items()
		if not max_items or len(rows) <= max_items:
			return rows
		from modules.utils import calendar_service_local_date
		today = get_datetime()
		def _distance(item):
			raw = item.get(date_key) or ''
			if date_key == 'first_aired':
				aired, _ = calendar_service_local_date(raw)
				if aired is None: return 99999
				return abs((aired - today).days)
			try:
				from datetime import datetime
				day = datetime.strptime(str(raw)[:10], '%Y-%m-%d').date()
			except Exception:
				return 99999
			return abs((day - today).days)
		return sorted(rows, key=_distance)[:max_items]
	except Exception:
		return rows

def trakt_calendar_public(page_no=None):
	"""All movie releases in the day window. No account filter. Capped to Public Calendar Max Items."""
	def _process(dummy):
		rows, seen = [], set()
		for item in get_trakt(params) or []:
			if not isinstance(item, dict): continue
			movie = item.get('movie') or {}
			ids = movie.get('ids') or {}
			if not ids.get('tmdb') and not ids.get('imdb'): continue
			key = ids.get('tmdb') or ids.get('imdb')
			if key in seen: continue
			seen.add(key)
			rows.append({
				'media_ids': {'tmdb': ids.get('tmdb', ''), 'imdb': ids.get('imdb', ''), 'tvdb': ids.get('tvdb', '')},
				'release_date': str(item.get('released') or '')[:10],
			})
		return rows
	start, finish = trakt_calendar_days(False, get_datetime())
	try: days = min(max(int(finish), 1), 33)
	except Exception: days = 33
	string = 'trakt_movie_calendar_public_%s_%s' % (start, days)
	params = {'path': 'calendars/all/movies/%s/%s', 'path_insert': (start, days), 'with_auth': False, 'fetch_all': True}
	rows = trakt_cache.cache_trakt_object(_process, string, params) or []
	rows = _trakt_public_calendar_cap(rows, 'release_date')
	newest_first = settings.calendar_sort_order() == 0
	rows.sort(key=lambda i: i.get('release_date') or '', reverse=newest_first)
	return rows

def trakt_get_public_calendar():
	"""All show airings in the day window. No account filter. Capped to Public Calendar Max Items."""
	def _process(dummy):
		rows = []
		for item in get_trakt(params) or []:
			if not isinstance(item, dict): continue
			episode = item.get('episode') or {}
			show = item.get('show') or {}
			if episode.get('season', 0) <= 0: continue
			ids = show.get('ids') or {}
			rows.append({
				'sort_title': '%s s%s e%s' % (show.get('title') or '', str(episode.get('season') or 0).zfill(2), str(episode.get('number') or 0).zfill(2)),
				'media_ids': ids,
				'season': episode.get('season'),
				'episode': episode.get('number'),
				'first_aired': item.get('first_aired'),
			})
		return [i for n, i in enumerate(rows) if i not in rows[n + 1:]]
	start, finish = trakt_calendar_days(False, get_datetime())
	try: days = min(max(int(finish), 1), 33)
	except Exception: days = 33
	string = 'trakt_get_public_calendar_%s_%s' % (start, days)
	params = {'path': 'calendars/all/shows/%s/%s', 'path_insert': (start, days), 'with_auth': False, 'fetch_all': True}
	data = trakt_cache.cache_trakt_object(_process, string, params) or []
	return _trakt_public_calendar_cap(data, 'first_aired')

def trakt_calendar_days(recently_aired, current_date):
	if recently_aired: start, finish = (current_date - timedelta(days=14)).strftime('%Y-%m-%d'), '14'
	else:
		previous_days = int(get_setting('sinanju.trakt.calendar_previous_days', '7'))
		future_days = int(get_setting('sinanju.trakt.calendar_future_days', '7'))
		start = (current_date - timedelta(days=previous_days)).strftime('%Y-%m-%d')
		finish = str(previous_days + future_days)
	return start, finish

def make_trakt_slug(name):
	import re
	name = name.strip()
	name = name.lower()
	name = re.sub('[^a-z0-9_]', '-', name)
	name = re.sub('--+', '-', name)
	return name

def trakt_get_activity():
	params = {'path': 'sync/last_activities%s', 'with_auth': True, 'pagination': False}
	return get_trakt(params)

def trakt_sync_activities(params=None, force_update=False, progress=None):
	if isinstance(params, dict): force_update = params.get('force_update', 'false') in ('true', 'True', True) or force_update
	# def clear_watched_tvshow_cache():
	# 	from modules.watched_status import clear_cache_watched_tvshow_status
	# 	clear_cache_watched_tvshow_status(watched_indicators=1)
	def refresh_token_check():
		current_time = time.time()
		sync_interval = int(get_setting('sinanju.trakt.sync_interval', '60')) * 60
		try: expires_at = float(get_setting('sinanju.trakt.expires'))
		except: expires_at = 0.0
		if current_time + sync_interval >= expires_at: return True
	def clear_properties(media_type):
		for item in ((True, True), (True, False), (False, True), (False, False)): kodi_utils.clear_property('1_%s_%s_%s_watched' % (media_type, item[0], item[1]))
	def _get_timestamp(date_time):
		return int(time.mktime(date_time.timetuple()))
	def _compare(latest, cached):
		try: result = _get_timestamp(js2date(latest, '%Y-%m-%dT%H:%M:%S.%fZ')) > _get_timestamp(js2date(cached, '%Y-%m-%dT%H:%M:%S.%fZ'))
		except: result = True
		return result
	def _check_daily_expiry():
		return int(time.time()) >= int(get_setting('sinanju.trakt.next_daily_clear', '0'))
	if refresh_token_check(): trakt_refresh_token()
	kodi_utils.sync_progress(progress, 'Checking Trakt', 6)
	if not force_update and _check_daily_expiry():
		trakt_cache.clear_daily_cache()
		set_setting('trakt.next_daily_clear', str(int(time.time()) + (24*3600)))
	if not settings.trakt_user_active() and not force_update: return 'no account'
	try: latest = trakt_get_activity()
	except: return 'failed'
	if not trakt_cache.valid_trakt_activities(latest): return 'failed'
	cached = trakt_cache.trakt_cache.get('trakt_get_activity')
	if not trakt_cache.valid_trakt_activities(cached): cached = trakt_cache.default_activities()
	fallback_date = '2020-01-01T00:00:01.000Z'
	if not force_update and not _compare(latest['all'], cached['all']):
		trakt_cache.reset_activity(latest)
		return 'not needed'
	lists_actions, refresh_movies_progress, refresh_shows_progress, clear_tvshow_watched_cache = [], False, False, False
	cached_movies, latest_movies = cached['movies'], latest['movies']
	cached_shows, latest_shows = cached['shows'], latest['shows']
	cached_episodes, latest_episodes = cached['episodes'], latest['episodes']
	cached_lists, latest_lists = cached['lists'], latest['lists']
	if force_update or _compare(latest['recommendations'], cached.get('recommendations', fallback_date)): trakt_cache.clear_trakt_recommendations()
	if force_update or _compare(latest['favorites'], cached.get('favorites', fallback_date)): trakt_cache.clear_trakt_favorites()
	if force_update or _compare(latest_movies.get('rated_at', fallback_date), cached_movies.get('rated_at', fallback_date)) \
			or _compare(latest_shows.get('rated_at', fallback_date), cached_shows.get('rated_at', fallback_date)):
		trakt_cache.clear_trakt_ratings()
	if force_update or _compare(latest_movies.get('watchlisted_at', fallback_date), cached_movies.get('watchlisted_at', fallback_date)) \
			or _compare(latest_movies.get('collected_at', fallback_date), cached_movies.get('collected_at', fallback_date)) \
			or _compare(latest_movies.get('watched_at', fallback_date), cached_movies.get('watched_at', fallback_date)):
		trakt_cache.clear_trakt_movie_calendar()
	if force_update or _compare(latest_movies['collected_at'], cached_movies.get('collected_at', fallback_date)): trakt_cache.clear_trakt_collection_watchlist_data('collection', 'movie')
	if force_update or _compare(latest_episodes['collected_at'], cached_episodes.get('collected_at', fallback_date)): trakt_cache.clear_trakt_collection_watchlist_data('collection', 'tvshow')
	if force_update or _compare(latest_movies['watchlisted_at'], cached_movies.get('watchlisted_at', fallback_date)): trakt_cache.clear_trakt_collection_watchlist_data('watchlist', 'movie')
	if force_update or _compare(latest_shows['watchlisted_at'], cached_shows.get('watchlisted_at', fallback_date)): trakt_cache.clear_trakt_collection_watchlist_data('watchlist', 'tvshow')
	if force_update or _compare(latest_shows['dropped_at'], cached_shows.get('dropped_at', fallback_date)):
		clear_properties('episode')
		trakt_cache.clear_trakt_hidden_data('dropped')
	if force_update or _compare(latest_movies['watched_at'], cached_movies.get('watched_at', fallback_date)):
		clear_properties('movie')
		if not trakt_indicators_movies(progress): return 'failed'
	if force_update or _compare(latest_episodes['watched_at'], cached_episodes.get('watched_at', fallback_date)):
		clear_properties('episode')
		if not trakt_indicators_tv(progress): return 'failed'
		# clear_tvshow_watched_cache = True
	if force_update or _compare(latest_movies['paused_at'], cached_movies.get('paused_at', fallback_date)): refresh_movies_progress = True
	if force_update or _compare(latest_episodes['paused_at'], cached_episodes.get('paused_at', fallback_date)): refresh_shows_progress = True
	if force_update or _compare(latest_lists['updated_at'], cached_lists.get('updated_at', fallback_date)): lists_actions.append('my_lists')
	if force_update or _compare(latest_lists['liked_at'], cached_lists.get('liked_at', fallback_date)): lists_actions.append('liked_lists')
	if refresh_movies_progress or refresh_shows_progress:
		progress_info = trakt_playback_progress(progress)
		if progress_info is None: return 'failed'
		if refresh_movies_progress:
			clear_properties('movie')
			if not trakt_progress_movies(progress_info): return 'failed'
		if refresh_shows_progress:
			clear_properties('episode')
			if not trakt_progress_tv(progress_info): return 'failed'
	if lists_actions:
		for item in lists_actions:
			trakt_cache.clear_trakt_list_data(item)
			trakt_cache.clear_trakt_list_contents_data(item)
	# if clear_tvshow_watched_cache: clear_watched_tvshow_cache()
	trakt_cache.reset_activity(latest)
	return 'success'

def trakt_force_sync(params=None):
	if not settings.trakt_user_active(): return kodi_utils.notification('Trakt account not authorised', 3000)
	progress = kodi_utils.progress_dialog('Trakt Sync')
	status = 'failed'
	try:
		status = trakt_sync_activities(force_update=True, progress=progress)
	except Exception as e:
		kodi_utils.logger('Trakt', 'Force sync failed: %s' % e)
	finally:
		kodi_utils.close_progress_dialog(progress)
	if status == 'failed': kodi_utils.notification('Trakt Sync Failed', 3000)
	else:
		kodi_utils.mark_boot_trakt_sync_ready()
		kodi_utils.notification('Trakt Sync Complete', 3000)
		kodi_utils.kodi_refresh()
	return status
