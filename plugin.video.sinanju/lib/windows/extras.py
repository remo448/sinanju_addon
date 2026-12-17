# -*- coding: utf-8 -*-
from threading import Thread
from datetime import datetime, timedelta
from windows.base_window import BaseDialog, window_manager, window_player, reopen_extras_after_trailer, play_trailer_after_dialog
from apis import tmdb_api, imdb_api, omdb_api, ai_api, trakt_api
from indexers import dialogs, people
from indexers.images import Images
from modules import kodi_utils, settings, watched_status
from modules.utils import change_image_resolution, adjust_premiered_date, get_datetime, make_thread_list_enumerate, batch_replace, get_current_timestamp
from modules.meta_lists import network_id_for_name, movie_genres, tvshow_genres, iso639_1_to_display_code
from modules.metadata import movieset_meta, episodes_meta, movie_meta, tvshow_meta
from modules.episode_tools import EpisodeTools
# logger = kodi_utils.logger

class Extras(BaseDialog):
	# 112 is the Keywords slot. It was control 12, and Kodi writes the list's "N Objects" count onto control 12.
	button_ids = (10, 11, 112, 13, 14, 15, 16, 17, 2050)
	plot_id, cast_id, recommended_id, related_id, more_like_this_id, ai_similar_id, reviews_id, comments_id, trivia_id = 2050, 2051, 2052, 2053, 2054, 2055, 2056, 2057, 2058
	blunders_id, parentsguide_id, in_lists_id, videos_id, year_id, genres_id, networks_id, collection_id = 2059, 2060, 2061, 2062, 2063, 2064, 2065, 2066
	parentsguide_icons = {'Sex & Nudity': kodi_utils.get_icon('sex_nudity'), 'Violence & Gore': kodi_utils.get_icon('violence'), 'Profanity': kodi_utils.get_icon('bad_language'),
							'Alcohol, Drugs & Smoking': kodi_utils.get_icon('drugs_alcohol'), 'Frightening & Intense Scenes': kodi_utils.get_icon('horror')}
	meta_ratings_values = (('Meta', 'metascore', 1), ('Tom/Critic', 'tomatometer', 2), ('Tom/User', 'tomatousermeter', 3), ('IMDb', 'imdb', 4), ('TMDb', 'tmdb', 5))
	media_alert = 'Press Info Button for [B]More Info[/B]'
	actor_alert = 'Press Context Button for [B]Search[/B]'
	list_alert = 'Press Context Button To [B]Like/Unlike List[/B]'
	
	def __init__(self, *args, **kwargs):
		BaseDialog.__init__(self, *args)
		self.control_id = None
		self.items_list_ids = (self.recommended_id, self.related_id, self.more_like_this_id, self.ai_similar_id, self.year_id,
								self.genres_id, self.networks_id, self.collection_id)
		self.text_list_ids = (self.reviews_id, self.trivia_id, self.blunders_id, self.parentsguide_id, self.comments_id)
		self.open_folder_list_ids = (self.in_lists_id,)
		self.empty_poster = kodi_utils.get_icon('box_office')
		self.addon_fanart = kodi_utils.addon_fanart()
		self.button_label_values = kodi_utils.extras_button_label_values()
		self.set_starting_constants(kwargs)
		self._load_completed()
		self.set_properties()
		self.tasks = (self.set_artwork, self.set_infoline1, self.set_infoline2, self.make_ratings, self.make_cast, self.make_recommended, self.make_related,
					self.make_more_like_this, self.make_ai_similar, self.make_imdb_extras, self.make_comments, self.make_in_lists, self.make_videos, self.make_year,
					self.make_genres, self.make_network, self.make_collection)

	def onInit(self):
		self.set_home_property('window_loaded', 'true')
		if kodi_utils.get_property('sinanju.extras_return_close') == '1':
			kodi_utils.hide_busy_dialog()
			# The return step's black cover lives in that plugin. It has to stay until this window is up.
			kodi_utils.set_property('sinanju.extras_return_open', '1')
		self._retain_extras_theme()
		for i in self.tasks: Thread(target=i).start()
		self._apply_button_labels()
		position = self.starting_position
		if not (position and self._focus_button(position[0])):
			self.set_default_focus()
			if position and not self._is_button(position[0]):
				try: self.set_returning_focus(*position)
				except: self.set_default_focus()

	def run(self):
		self.doModal()
		reopen = getattr(self, '_trailer_reopen', None)
		play_url = getattr(self, '_trailer_play_url', None)
		self._trailer_reopen = None
		self._trailer_play_url = None
		self.clearProperties()
		# Keep the extras theme until a trailer has finished and Extras is back.
		# Releasing here used to run only after that, because playback waited inside doModal.
		if not (reopen or play_url): self._release_extras_theme()
		if self.selected: self.execute_code(self.selected)
		# Leave the return-step cover up. Removing it here is the blank folder between Extras and the trailer.
		if play_url: play_trailer_after_dialog(play_url)
		if reopen: reopen_extras_after_trailer(reopen)
		if reopen or play_url: self._release_extras_theme()
		self._finish_extras_return(reopen, play_url)

	def onClick(self, controlID):
		self.control_id = None
		if controlID in self.button_ids:
			self._clicked_button = controlID
			# The return step keeps the first button in its address. Back from a later list uses this.
			kodi_utils.set_property('sinanju.extras_return_button', str(controlID))
			return exec('self.%s()' % self.button_action_dict[controlID])
		else: self.control_id = controlID

	def onAction(self, action):
		if action in self.closing_actions: return window_manager(self)
		if action == self.info_action:
			focus_id = self.getFocusId()
			if not focus_id in self.items_list_ids: return
			kodi_utils.show_busy_dialog()
			from modules.metadata import movie_meta, tvshow_meta
			chosen_listitem = self.get_listitem(focus_id)
			function = movie_meta if self.media_type == 'movie' else tvshow_meta
			meta = function('tmdb_id', chosen_listitem.getProperty('tmdb_id'), self.tmdb_api_key, self.mpaa_region, self.current_date)
			kodi_utils.hide_busy_dialog()
			self.show_extrainfo(meta)
		elif action in self.context_actions:
			focus_id = self.getFocusId()
			if focus_id == self.cast_id:
				person_name = self.get_listitem(focus_id).getProperty(self.item_action_dict[focus_id])
				return people.person_search(person_name)
			elif focus_id == self.in_lists_id:
				if not settings.trakt_user_active(): return self.notification('Trakt account not authorised')
				kodi_utils.show_busy_dialog()
				try:
					list_item, position = self.get_listitem(focus_id), self.get_position(focus_id)
					chosen = self.get_attribute(self, list_item.getProperty(self.item_action_dict[focus_id]))[self.get_position(focus_id)]
					user, list_slug = chosen['user']['ids']['slug'], chosen['ids']['slug']
					list_id = (chosen.get('ids') or {}).get('trakt')
					if chosen.get('type') == 'official' or user == 'Trakt Official': user = 'Trakt Official'
					payload = {'user': user, 'list_slug': list_slug, 'refresh': 'false'}
					if list_id not in (None, '', 0, '0'): payload['list_id'] = list_id
					elif user == 'Trakt Official':
						kodi_utils.hide_busy_dialog()
						return self.notification('Error with Trakt List')
					function, new_value = (trakt_api.trakt_like_a_list, 'true') if list_item.getProperty('liked_status') == 'false' else (trakt_api.trakt_unlike_a_list, 'false')
					new_value = 'true' if list_item.getProperty('liked_status') == 'false' else 'false'
					if function(payload): list_item.setProperty('liked_status', new_value)
				except:
					kodi_utils.hide_busy_dialog()
					return self.notification('Error with Trakt List')
				kodi_utils.hide_busy_dialog()
			else: return
		if not self.control_id: return
		if action in self.selection_actions:
			try: chosen_var = self.get_listitem(self.control_id).getProperty(self.item_action_dict[self.control_id])
			except: return
			if not chosen_var: return
			position = self.get_position(self.control_id)
			if self.control_id in self.items_list_ids:
				self.set_current_params()
				self.new_params = {'mode': 'extras_menu_choice', 'tmdb_id': chosen_var, 'media_type': self.media_type, 'is_external': self.is_external, 'stacked': 'true'}
				return window_manager(self)
			elif self.control_id == self.cast_id:
				self.set_current_params()
				self.new_params = {'mode': 'person_data_dialog', 'key_id': chosen_var, 'reference_tmdb_id': self.tmdb_id, 'is_external': self.is_external, 'stacked': 'true'}
				return window_manager(self)
			elif self.control_id == self.videos_id:
				self.set_current_params(set_starting_position=False)
				self.current_params['starting_position'] = [self.control_id, position]
				# Stopping the trailer reloads the return step. That step still names the
				# button that opened the list, so remember this one until Extras is back.
				kodi_utils.set_property('sinanju.extras_trailer_button', str(self.control_id))
				self.window_player_url = 'plugin://plugin.video.youtube/play/?video_id=%s' % chosen_var
				return window_player(self)
			elif self.control_id in self.text_list_ids:
				if self.control_id == self.parentsguide_id: return self.show_text_media(text=chosen_var)
				else: return self.select_item(self.control_id, self.show_text_media(text=self.get_attribute(self, chosen_var), current_index=position))
			elif self.control_id in self.open_folder_list_ids:
				try: chosen_var = self.get_listitem(self.control_id).getProperty(self.item_action_dict[self.control_id])
				except: return
				if not chosen_var: return
				try:
					chosen = self.get_attribute(self, chosen_var)[position]
					list_name = chosen['name']
					user = ((chosen.get('user') or {}).get('ids') or {}).get('slug')
					slug = (chosen.get('ids') or {}).get('slug')
					list_id = (chosen.get('ids') or {}).get('trakt')
					if chosen.get('type') == 'official' or user == 'Trakt Official':
						user = 'Trakt Official'
					url_params = {'mode': 'trakt.list.build_trakt_list', 'user': user, 'slug': slug, 'list_type': 'user_lists', 'list_name': list_name}
					if list_id not in (None, '', 0, '0'): url_params['list_id'] = list_id
					self._clicked_button = self.control_id
					self._open_folder(url_params)
				except: return
			else: return

	def make_ratings(self, win_prop=4000):
		data, current_settings = self.get_omdb_ratings()
		final_ratings = []
		if not current_settings: return
		if len(data) == 1: return
		if len(current_settings) == 1:
			try:
				data = data[next((i[1] for i in self.meta_ratings_values if i[0] == current_settings[0]))]
				rating = data['rating']
				if rating in ('', '%'): return
				if data['rating'] in ('', '%'): return
				return self.set_infoline1(rating_data=data)
			except: return
		elif win_prop == 4000: self.set_infoline1(remove_rating=True)
		for check, prop, _id in self.meta_ratings_values:
			try:
				if check not in current_settings: continue
				rating = data[prop]['rating']
				if rating in ('', '%'): continue
				final_ratings.append({'prop': prop, '_id': _id, 'rating': rating, 'icon': data[prop]['icon']})
			except: pass
		if not final_ratings: return
		if len(final_ratings) == 1: return self.set_infoline1(rating_data=final_ratings[0])
		for item in final_ratings:
			self.setProperty('%s_rating' % item['prop'], 'true')
			self.set_label(win_prop + item['_id'], item['rating'])
			self.set_image(win_prop + 100 + item['_id'], 'sinanju_flags/ratings/%s' % item['icon'])

	def make_plot_and_tagline(self):
		self.plot = self.meta_get('tvshow_plot', '') or self.meta_get('plot', '') or ''
		if not self.plot: return
		self.tagline = self.meta_get('tagline') or ''
		if self.tagline: self.plot = '[I]%s[/I][CR][CR]%s' % (self.tagline, self.plot)
		if self.plot_id in self.enabled_lists: self.setProperty('plot_enabled', 'true')

	def make_imdb_extras(self):
		imdb_extras = imdb_api.imdb_extras(self.imdb_id)
		self.make_reviews(imdb_extras['reviews'])
		self.make_trivia(imdb_extras['trivia'])
		self.make_blunders(imdb_extras['blunders'])
		self.make_parentsguide(imdb_extras['parentsguide'])

	def make_cast(self):
		if not self.cast_id in self.enabled_lists: return
		def builder():
			cast = self.meta_get('cast')
			for item in cast:
				try:
					listitem = self.make_listitem()
					name, role = item['name'], item['role']
					listitem.setProperty('name', '%s%s' % (name, ' as %s' % role if role else ''))
					listitem.setProperty('cast_name', name)
					listitem.setProperty('cast_role', role or '')
					listitem.setProperty('name_lookup', name)
					listitem.setProperty('thumbnail', item['thumbnail'] or icon)
					listitem.setProperty('info_alert', self.actor_alert)
					yield listitem
				except: pass
		try:
			icon = kodi_utils.get_icon('empty_person')
			item_list = list(builder())
			self.setProperty('cast.number', 'x%s' % len(item_list))
			self.item_action_dict[self.cast_id] = 'name_lookup'
			self.add_items(self.cast_id, item_list)
		except: pass

	def make_recommended(self):
		if not self.recommended_id in self.enabled_lists: return
		try:
			function = tmdb_api.tmdb_movies_recommendations if self.media_type == 'movie' else tmdb_api.tmdb_tv_recommendations
			data = function(self.tmdb_id, 1)['results']
			item_list = list(self.make_tmdb_listitems(data))
			self.setProperty('recommended.number', 'x%s' % len(item_list))
			self.item_action_dict[self.recommended_id] = 'tmdb_id'
			self.add_items(self.recommended_id, item_list)
		except: pass

	def make_related(self):
		if not self.related_id in self.enabled_lists: return
		def builder(position, item):
			try:
				details = function('trakt_dict', item, self.tmdb_api_key, self.mpaa_region, self.current_date, current_time=None)
				poster = details['poster']
				if poster: poster = settings.rpdb_poster(self.rpdb_api_key, self.rpdb_format, details.get('rpdb_poster'), poster)
				else: poster = self.empty_poster
				listitem = self.make_listitem()
				listitem.setProperty('name', details['title'])
				listitem.setProperty('release_date', details['year'])
				listitem.setProperty('vote_average', '%.1f' % details['rating'])
				listitem.setProperty('thumbnail', poster)
				listitem.setProperty('tmdb_id', str(details['tmdb_id']))
				listitem.setProperty('info_alert', self.media_alert)
				self._mark_completed(listitem, details['tmdb_id'], details)
				item_list_append((listitem, position))
			except: pass
		if self.media_type == 'movie': data_function, function = trakt_api.trakt_movies_related, movie_meta
		else: data_function, function = trakt_api.trakt_tv_related, tvshow_meta
		data = [i['ids'] for i in data_function(self.imdb_id)]
		item_list = []
		item_list_append = item_list.append
		threads = list(make_thread_list_enumerate(builder, data))
		[i.join() for i in threads]
		item_list.sort(key=lambda k: k[1])
		item_list = [i[0] for i in item_list]
		self.setProperty('related.number', 'x%s' % len(item_list))
		self.item_action_dict[self.related_id] = 'tmdb_id'
		self.add_items(self.related_id, item_list)

	def make_more_like_this(self):
		if not self.more_like_this_id in self.enabled_lists: return
		def builder(position, item):
			try:
				details = function('imdb_id', item, self.tmdb_api_key, self.mpaa_region, self.current_date, current_time=None)					
				listitem = self.make_listitem()
				poster = details['poster']
				if poster: poster = settings.rpdb_poster(self.rpdb_api_key, self.rpdb_format, details.get('rpdb_poster'), poster)
				else: poster = self.empty_poster
				listitem.setProperty('name', details['title'])
				listitem.setProperty('release_date', details['year'])
				listitem.setProperty('vote_average', '%.1f' % details['rating'])
				listitem.setProperty('thumbnail', poster)
				listitem.setProperty('tmdb_id', str(details['tmdb_id']))
				listitem.setProperty('info_alert', self.media_alert)
				self._mark_completed(listitem, details['tmdb_id'], details)
				item_list_append((listitem, position))
			except: pass
		data = imdb_api.imdb_more_like_this(self.imdb_id)
		function = movie_meta if self.media_type == 'movie' else tvshow_meta
		item_list = []
		item_list_append = item_list.append
		threads = list(make_thread_list_enumerate(builder, data))
		[i.join() for i in threads]
		item_list.sort(key=lambda k: k[1])
		item_list = [i[0] for i in item_list]
		self.setProperty('more_like_this.number', 'x%s' % len(item_list))
		self.item_action_dict[self.more_like_this_id] = 'tmdb_id'
		self.add_items(self.more_like_this_id, item_list)

	def make_ai_similar(self):
		if not self.ai_similar_id in self.enabled_lists: return
		def builder(position, item):
			try:
				details = function('tmdb_id', item['id'], self.tmdb_api_key, self.mpaa_region, self.current_date, current_time=None)					
				listitem = self.make_listitem()
				poster = details['poster']
				if poster: poster = settings.rpdb_poster(self.rpdb_api_key, self.rpdb_format, details.get('rpdb_poster'), poster)
				else: poster = self.empty_poster
				listitem.setProperty('name', details['title'])
				listitem.setProperty('release_date', details['year'])
				listitem.setProperty('vote_average', '%.1f' % details['rating'])
				listitem.setProperty('thumbnail', poster)
				listitem.setProperty('tmdb_id', str(details['tmdb_id']))
				listitem.setProperty('info_alert', self.media_alert)
				self._mark_completed(listitem, details['tmdb_id'], details)
				item_list_append((listitem, position))
			except: pass
		try:
			data = ai_api.ai_similar('%s|%s' % (self.media_type, self.tmdb_id))['results']
			function = movie_meta if self.media_type == 'movie' else tvshow_meta
			item_list = []
			item_list_append = item_list.append
			threads = list(make_thread_list_enumerate(builder, data))
			[i.join() for i in threads]
			item_list.sort(key=lambda k: k[1])
			item_list = [i[0] for i in item_list]
			self.setProperty('ai_similar.number', 'x%s' % len(item_list))
			self.item_action_dict[self.ai_similar_id] = 'tmdb_id'
			self.add_items(self.ai_similar_id, item_list)
		except: pass

	def make_reviews(self, all_reviews):
		if not self.reviews_id in self.enabled_lists: return
		def builder():
			for item in self.all_reviews:
				try:
					listitem = self.make_listitem()
					listitem.setProperty('text', item)
					listitem.setProperty('content_list', 'all_reviews')
					yield listitem
				except: pass
		try:
			self.all_reviews = all_reviews
			item_list = list(builder())
			self.setProperty('imdb_reviews.number', 'x%s' % len(item_list))
			self.item_action_dict[self.reviews_id] = 'content_list'
			self.add_items(self.reviews_id, item_list)
		except: pass

	def make_comments(self):
		if not self.comments_id in self.enabled_lists: return
		def builder():
			for item in self.all_comments:
				try:
					listitem = self.make_listitem()
					listitem.setProperty('text', item)
					listitem.setProperty('content_list', 'all_comments')
					yield listitem
				except: pass
		try:
			self.all_comments = trakt_api.trakt_comments(self.media_type, self.imdb_id)
			item_list = list(builder())
			self.setProperty('trakt_comments.number', 'x%s' % len(item_list))
			self.item_action_dict[self.comments_id] = 'content_list'
			self.add_items(self.comments_id, item_list)
		except: pass

	def make_in_lists(self):
		if not self.in_lists_id in self.enabled_lists: return
		def builder():
			for count, item in enumerate(self.all_in_lists, 1):
				try:
					listitem = self.make_listitem()
					user_slug = ((item.get('user') or {}).get('ids') or {}).get('slug') or ''
					if item.get('type') == 'official': user_slug = 'Trakt Official'
					compare = ((item.get('ids') or {}).get('slug'), user_slug)
					tid = (item.get('ids') or {}).get('trakt')
					if (tid not in (None, '', 0, '0') and str(tid) in liked_ids) or compare in liked_pairs: liked = 'true'
					else: liked = 'false'
					likes = item.get('likes', '')
					likes_insert = '[CR]%s %s' % (likes, 'Likes' if likes > 1 else 'Like') if likes else '' 
					listitem.setProperty('name', template % (count, batch_replace(item['name'].upper(), replacements), likes_insert, user_slug, item['item_count']))
					listitem.setProperty('content_list', 'all_in_lists')
					listitem.setProperty('thumbnail', icon)
					listitem.setProperty('liked_status', liked)
					listitem.setProperty('info_alert', self.list_alert if settings.trakt_user_active() else '')
					yield listitem
				except: pass
		try:
			icon = kodi_utils.get_icon('trakt')
			liked_pairs, liked_ids = [], set()
			if settings.trakt_user_active():
				try:
					for i in trakt_api.trakt_get_lists('liked_lists') or []:
						lst = i.get('list') or {}
						ids = lst.get('ids') or {}
						tid = ids.get('trakt')
						if tid not in (None, '', 0, '0'): liked_ids.add(str(tid))
						user_s = ((lst.get('user') or {}).get('ids') or {}).get('slug') or ''
						if lst.get('type') == 'official': user_s = 'Trakt Official'
						liked_pairs.append((ids.get('slug'), user_s))
				except: liked_pairs, liked_ids = [], set()
			template, replacements = '%02d.[CR][B]%s[/B]%s[CR][CR]by %s[CR](x%02d)', (('-', ' '), ('_', ' '), ('.', ' '))
			self.all_in_lists = trakt_api.trakt_lists_with_media(self.media_type, self.imdb_id)
			item_list = list(builder())
			self.setProperty('trakt_in_lists.number', 'x%s' % len(item_list))
			self.item_action_dict[self.in_lists_id] = 'content_list'
			self.add_items(self.in_lists_id, item_list)
		except: pass

	def make_trivia(self, all_trivia):
		if not self.trivia_id in self.enabled_lists: return
		def builder():
			for item in self.all_trivia:
				try:
					listitem = self.make_listitem()
					listitem.setProperty('text', item)
					listitem.setProperty('content_list', 'all_trivia')
					yield listitem
				except: pass
		try:
			self.all_trivia = all_trivia
			item_list = list(builder())
			self.setProperty('imdb_trivia.number', 'x%s' % len(item_list))
			self.item_action_dict[self.trivia_id] = 'content_list'
			self.add_items(self.trivia_id, item_list)
		except: pass

	def make_blunders(self, all_blunders):
		if not self.blunders_id in self.enabled_lists: return
		def builder():
			for item in self.all_blunders:
				try:
					listitem = self.make_listitem()
					listitem.setProperty('text', item)
					listitem.setProperty('content_list', 'all_blunders')
					yield listitem
				except: pass
		try:
			self.all_blunders = all_blunders
			item_list = list(builder())
			self.setProperty('imdb_blunders.number', 'x%s' % len(item_list))
			self.item_action_dict[self.blunders_id] = 'content_list'
			self.add_items(self.blunders_id, item_list)
		except: pass

	def make_parentsguide(self, all_parentsguide):
		if not self.parentsguide_id in self.enabled_lists: return
		def builder():
			for item in all_parentsguide:
				try:
					listitem = self.make_listitem()
					name = item['title']
					ranking = item['ranking'].upper()
					if ranking == 'NONE': ranking = 'NO RANK'
					if item['content']: ranking += ' (x%02d)' % item['total_count']
					icon = self.parentsguide_icons[name]
					listitem.setProperty('name', name)
					listitem.setProperty('ranking', ranking)
					listitem.setProperty('thumbnail', icon)
					listitem.setProperty('content', item['content'])
					yield listitem
				except: pass
		try:
			item_list = list(builder())
			self.setProperty('imdb_parentsguide.number', 'x%s' % len(item_list))
			self.item_action_dict[self.parentsguide_id] = 'content'
			self.add_items(self.parentsguide_id, item_list)
		except: pass

	def make_videos(self):
		if not self.videos_id in self.enabled_lists: return
		def _sort_trailers(trailers):
			lang = (settings.meta_language() or 'en').split('-')[0]
			def _lang_rank(item):
				iso = (item.get('iso_639_1') or '').split('-')[0]
				if iso == lang: return 0
				if iso in ('en', '', 'xx'): return 1
				return 2
			def _by_lang(items):
				return sorted(items, key=_lang_rank)
			official_trailers = _by_lang([i for i in trailers if i['official'] and i['type'] == 'Trailer' and 'official trailer' in i['name'].lower()])
			other_official_trailers = _by_lang([i for i in trailers if i['official'] and i['type'] == 'Trailer' and not i in official_trailers])
			other_trailers = _by_lang([i for i in trailers if i['type'] == 'Trailer' and not i in official_trailers  and not i in other_official_trailers])
			teaser_trailers = _by_lang([i for i in trailers if i['type'] == 'Teaser'])
			full_trailers = official_trailers + other_official_trailers + other_trailers + teaser_trailers
			features = _by_lang([i for i in trailers if not i in full_trailers])
			return full_trailers + features
		def builder():
			for item in all_trailers:
				try:
					listitem = self.make_listitem()
					key = item['key']
					listitem.setProperty('name', item['name'])
					listitem.setProperty('thumbnail', 'https://img.youtube.com/vi/%s/0.jpg' % key)
					listitem.setProperty('key_id', key)
					yield listitem
				except: pass
		try:
			all_trailers = _sort_trailers(self.meta_get('all_trailers', []))
			item_list = list(builder())
			self.setProperty('youtube_videos.number', 'x%s' % len(item_list))
			self.item_action_dict[self.videos_id] = 'key_id'
			self.add_items(self.videos_id, item_list)
		except: pass

	def make_year(self):
		if not self.year_id in self.enabled_lists: return
		try:
			function = tmdb_api.tmdb_movies_year if self.media_type == 'movie' else tmdb_api.tmdb_tv_year
			data = self.remove_current_tmdb_mediaitem(function(self.year, 1)['results'])
			item_list = list(self.make_tmdb_listitems(data))
			self.setProperty('more_from_year.number', 'x%s' % len(item_list))
			self.item_action_dict[self.year_id] = 'tmdb_id'
			self.add_items(self.year_id, item_list)
		except: pass

	def make_genres(self):
		if not self.genres_id in self.enabled_lists: return
		try:
			function, genre_list = (tmdb_api.tmdb_movies_genres, movie_genres()) if self.media_type == 'movie' else (tmdb_api.tmdb_tv_genres, tvshow_genres())
			genre_list = ','.join([i['id'] for i in genre_list if i['name'] in self.genre])
			data = self.remove_current_tmdb_mediaitem(function(genre_list, 1)['results'])
			item_list = list(self.make_tmdb_listitems(data))
			self.setProperty('more_from_genres.number', 'x%s' % len(item_list))
			self.item_action_dict[self.genres_id] = 'tmdb_id'
			self.add_items(self.genres_id, item_list)
		except: pass

	def make_network(self):
		if not self.networks_id in self.enabled_lists: return
		try:
			network = self.meta_get('studio')[0]
			if self.media_type == 'movie':
				network_id = next(i['id'] for i in tmdb_api.tmdb_company_id(network)['results'] if i['name'] == network)
			else: network_id = network_id_for_name(network)
			if not network_id: return
			function = tmdb_api.tmdb_movies_companies if self.media_type == 'movie' else tmdb_api.tmdb_tv_networks
			data = self.remove_current_tmdb_mediaitem(function(network_id, 1)['results'])
			item_list = list(self.make_tmdb_listitems(data))
			self.setProperty('more_from_networks.number', 'x%s' % len(item_list))
			self.item_action_dict[self.networks_id] = 'tmdb_id'
			self.add_items(self.networks_id, item_list)
		except: pass

	def make_collection(self):
		if self.media_type != 'movie': return
		if not self.collection_id in self.enabled_lists: return
		try: coll_id = self.extra_info_get('collection_id')
		except: return
		if not coll_id: return
		try:
			data = movieset_meta(coll_id, self.tmdb_api_key)
			item_list = list(self.make_tmdb_listitems(sorted(data['parts'], key=lambda k: k['release_date'] or '2050')))
			self.setProperty('more_from_collection.name', data['title'])
			self.setProperty('more_from_collection.overview', data['plot'] or data['title'])
			self.setProperty('more_from_collection.poster', data['poster'] or self.empty_poster)
			self.setProperty('more_from_collection.number', 'x%s' % len(item_list))
			self.item_action_dict[self.collection_id] = 'tmdb_id'
			self.add_items(self.collection_id, item_list)
		except: pass

	def get_omdb_ratings(self):
		if not self.display_extra_ratings: return None, None
		current_settings = settings.extras_enabled_ratings()
		if not current_settings: return None, None
		data = self.meta_get('extra_ratings', None) or omdb_api.fetch_ratings_info(self.meta, self.omdb_api)
		if not data: return None, None
		if data['tmdb']['rating'] == '' and self.rating is not None: data['tmdb']['rating'] = self.rating
		return data, current_settings

	def get_release_year(self, release_data):
		try:
			if release_data in ('', None): release_data = 'N/A'
			else: release_data = release_data.split('-')[0]
		except: pass
		return release_data

	def get_progress(self, percent_watched):
		return '%s%% Watched' % percent_watched

	def get_finish(self, percent_watched):
		finish_str = 'No Finish Time'
		if self.duration_data:
			label = 'Finish Rewatching' if percent_watched == '100' else 'Finish Watching'
			kodi_clock = self.get_infolabel('System.Time')
			if any(i in kodi_clock for i in ('AM', 'PM')): _format = '%I:%M %p'
			else: _format = '%H:%M'
			if percent_watched in ('0', '100'): remaining_time = self.duration_data
			else: remaining_time = ((100 - int(percent_watched))/100) * self.duration_data
			current_time = datetime.now()
			finish_time = current_time + timedelta(minutes=remaining_time)
			finished = finish_time.strftime(_format)
			finish_str = '%s: %s' % (label, finished)
		return finish_str

	def get_duration(self):
		time_str = ''
		if self.duration_data:
			hour, minute = divmod(self.duration_data, 60)
			if hour: time_str += '%dh' % hour
			if minute: time_str += '%s%sm' % (' ' if hour else '', '%d' % minute if minute < 10 else '%02d' % minute)
		return time_str

	def get_last_aired(self):
		if self.extra_info_get('last_episode_to_air', False):
			last_ep = self.extra_info_get('last_episode_to_air')
			last_aired = 'S%.2dE%.2d' % (last_ep['season_number'], last_ep['episode_number'])
		else: return ''
		return 'Last Aired: %s' % last_aired

	def get_next_aired(self):
		if self.status in ('', 'Ended', 'Canceled'): return ''
		if self.extra_info_get('next_episode_to_air', False):
			next_ep = self.extra_info_get('next_episode_to_air')
			next_aired = 'S%.2dE%.2d' % (next_ep['season_number'], next_ep['episode_number'])
		else: return ''
		return 'Next Aired: %s' % next_aired

	def get_next_episode(self):
		self.nextep_season, self.nextep_episode = None, None
		value, curr_season_data, episode_date = '', [], None
		try:
			try:
				nextep_content = settings.nextep_method()
				ep_list = watched_status.get_next_episodes(nextep_content)
				ep_data = next((i for i in ep_list if i['media_ids']['tmdb'] == self.tmdb_id), None)
				orig_season, orig_episode = ep_data.get('season'), ep_data.get('episode')
			except: orig_season, orig_episode = 1, 0
			season_data = self.meta_get('season_data')
			watched_info = watched_status.watched_info_episode(self.tmdb_id, watched_status.get_database(settings.watched_indicators()))
			nextep_season, nextep_episode = watched_status.get_next(orig_season, orig_episode, watched_info, season_data, nextep_content, self.meta)
			if not nextep_season: return
			episodes_data = episodes_meta(nextep_season, self.meta)
			item = next((i for i in episodes_data if i['episode'] == nextep_episode), None)
			item_get = item.get
			episode_date, premiered = adjust_premiered_date(item_get('premiered'), settings.date_offset())
			if episode_date and self.current_date >= episode_date:
				self.nextep_season, self.nextep_episode = nextep_season, nextep_episode
				value = 'Next Episode: S%.2dE%.2d' % (self.nextep_season, self.nextep_episode)
		except: pass
		return value

	def make_tvshow_browse_params(self):
		all_episodes = settings.default_all_episodes()
		if all_episodes:
			if all_episodes == 1 and self.meta_get('total_seasons') > 1: url_params = {'mode': 'build_season_list', 'tmdb_id': self.tmdb_id}
			else: url_params = {'mode': 'build_episode_list', 'tmdb_id': self.tmdb_id, 'season': 'all'}
		else: url_params = {'mode': 'build_season_list', 'tmdb_id': self.tmdb_id}
		return url_params

	def remove_current_tmdb_mediaitem(self, data):
		return [i for i in data if int(i['id']) != self.tmdb_id]

	def _load_completed(self):
		# One read, before the poster threads start. A resume row is not in these maps.
		self._completed_movies, self._completed_shows = set(), {}
		try:
			if self.media_type == 'movie':
				self._completed_movies = set(str(k) for k in (watched_status.watched_info_movie() or {}))
			else:
				self._completed_shows = watched_status.watched_info_tvshow() or {}
		except Exception:
			pass

	def _mark_completed(self, listitem, tmdb_id, meta=None):
		# Tick only a finished movie, or a show caught up with every aired episode.
		# Matches the show-list overlay. Nothing aired stays unticked (aired 0 would otherwise count as complete).
		try:
			tid = str(tmdb_id)
			if self.media_type == 'movie':
				if tid in self._completed_movies: listitem.setProperty('watched', 'true')
				return
			info = self._completed_shows.get(tid)
			if not info or not info.get('total_played'): return
			if meta is None:
				meta = tvshow_meta('tmdb_id', tid, self.tmdb_api_key, self.mpaa_region, self.current_date)
			if not meta or meta.get('total_aired_eps') == 0: return
			aired = watched_status.progress_aired_eps(meta)
			if not aired: return
			playcount, _watched, _unwatched = watched_status.get_watched_status_tvshow(info, aired)
			if playcount == 1: listitem.setProperty('watched', 'true')
		except Exception:
			pass

	def make_tmdb_listitems(self, data):
		used_ids = []
		append = used_ids.append
		name_key = 'title' if self.media_type == 'movie' else 'name'
		release_key = 'release_date' if self.media_type == 'movie' else 'first_air_date'
		for item in data:
			try:
				tmdb_id = item['id']
				if tmdb_id in used_ids: continue
				listitem = self.make_listitem()
				year = self.get_release_year(item[release_key])
				poster = 'https://image.tmdb.org/t/p/%s%s' % ('w300', item['poster_path']) if item['poster_path'] else ''
				if poster:
					media = 'movie' if self.media_type == 'movie' else 'series'
					template = 'https://api.ratingposterdb.com/%s/tmdb/poster-default/%s-%s.jpg?fallback=true' % ('%s', media, str(item['id']))
					poster = settings.rpdb_poster(self.rpdb_api_key, self.rpdb_format, template, poster)
				else: poster = self.empty_poster
				listitem.setProperties({'name': item[name_key], 'release_date': year, 'vote_average': '%.1f' % item['vote_average'],
										'thumbnail': poster, 'tmdb_id': str(tmdb_id), 'info_alert': self.media_alert})
				self._mark_completed(listitem, tmdb_id)
				append(tmdb_id)
				yield listitem
			except: pass

	def set_artwork(self):
		self.set_image(202, self.fanart)
		if self.clearlogo: self.set_image(201, self.clearlogo)
		else: self.setProperty('clearlogo', 'false')
		self.set_image(200, self.poster)

	def show_text_media(self, text, poster=None, current_index=None):
		return self.open_window(('windows.extras', 'ShowTextMedia'), 'textviewer_media.xml', text=text, poster=poster or self.poster, current_index=current_index)

	def tvshow_browse(self):
		self._open_folder(self.make_tvshow_browse_params())

	def movies_play(self):
		# Close Extras before scrape/play — otherwise results/resolve (and then the movie)
		# sit under extras.xml and playback looks like it is running "behind" the UI.
		self.close_all()
		self.selected = 'RunPlugin(%s)' % self.build_url({
			'mode': 'playback.%s' % self.playback_key, 'media_type': 'movie', 'tmdb_id': self.tmdb_id,
			self.playback_key: self.playback_key
		})
		self.close()

	def show_plot(self):
		return self.show_text_media(text=self.plot)

	def show_trailers(self):
		if not kodi_utils.addon_installed('plugin.video.youtube') or not kodi_utils.addon_enabled('plugin.video.youtube'):
			return kodi_utils.notification('Youtube Plugin needed for playback')
		trailer = self.meta_get('trailer')
		if not trailer:
			return kodi_utils.notification('No trailer available')
		self.set_current_params(set_starting_position=False)
		# onClick clears control_id before the action runs. The clicked button is what should be focused when the trailer ends.
		# Button 10 is the top-left one when that click was not recorded.
		clicked = getattr(self, '_clicked_button', None) or 10
		self.current_params['starting_position'] = [clicked, 0]
		kodi_utils.set_property('sinanju.extras_trailer_button', str(clicked))
		self.window_player_url = trailer
		return window_player(self)

	def show_images(self):
		return Images().run({'mode': 'tmdb_media_image_results', 'media_type': self.media_type, 'tmdb_id': self.tmdb_id, 'rootname': self.rootname})

	def show_extrainfo(self, meta=None):
		if meta:
			text = '[B]  •  [/B]'.join([i for i in (meta.get('year'), str(round(meta.get('rating'), 1)) if meta.get('rating') not in (0, 0.0, None) else None,
									meta.get('mpaa')) if i]) + '[CR][CR]%s' % meta.get('plot')
			poster = meta.get('poster', self.empty_poster)
		else: text, poster = dialogs.media_extra_info_choice({'media_type': self.media_type, 'meta': self.meta}), self.poster
		return self.show_text_media(text=text, poster=poster)

	def show_genres(self):
		if not self.genre: return
		genre_id = dialogs.genres_choice({'genres_list': movie_genres() if self.media_type == 'movie' else tvshow_genres(), 'genres': self.genre, 'poster': self.poster})
		if not genre_id: return
		mode, action = ('build_movie_list', 'tmdb_movies_genres') if self.media_type == 'movie' else ('build_tvshow_list', 'tmdb_tv_genres')
		self._open_folder({'mode': mode, 'action': action, 'key_id': genre_id})

	def _open_folder(self, params):
		# Inside the addon, load the new list while Extras is still covering the
		# one underneath. Closing first left that list on screen for the whole fetch.
		# A return step sits under the list so Back opens Extras again.
		kodi_utils.clear_property('sinanju.window_stack')
		if self.is_external == 'true':
			self.close_all()
			self.folder_runner(params)
			self.close()
			return
		# A second click while the first list is still loading used to start another wait
		# and Extras never closed, so the genre looked like it did nothing.
		if getattr(self, '_opening_folder', False): return
		self._opening_folder = True
		try:
			kodi_utils.clear_property('sinanju.extras_return_close')
			path = kodi_utils.folder_path() or ''
			done = kodi_utils.get_property('sinanju.folder_done') or ''
			ready = True
			if 'mode=extras_return_choice' not in path and 'mode=extras_return_choice' not in done:
				return_params = {'mode': 'extras_return_choice', 'tmdb_id': self.tmdb_id, 'media_type': self.media_type, 'is_external': 'false'}
				if getattr(self, 'anthology_season', None) not in (None, ''):
					return_params['simkl_anthology'] = 'true'
					return_params['season'] = self.anthology_season
					if str(self.meta_get('extras_match_list') or '') == 'true': return_params['anthology_list'] = 'true'
				button_id = getattr(self, '_clicked_button', None)
				if button_id: return_params['button_id'] = str(button_id)
				# One try only. A second update of this same URL is the Back path: it opens Extras
				# again. Leave the pass flag set if it did not start, so a late run stays the forward path.
				kodi_utils.set_property('sinanju.extras_return_pass', '1')
				ready = self._push_folder(return_params, attempts=1)
			if ready and self._push_folder(params):
				dialogs.hide_return_cover()
				self.close()
		finally:
			self._opening_folder = False

	def _folder_needle_groups(self, params):
		from urllib.parse import quote
		if params.get('action') and params.get('key_id') not in (None, ''):
			pairs = (('action', params['action']), ('key_id', params['key_id']))
		else:
			pairs = (('mode', params.get('mode', '')),)
		groups = []
		for key, value in pairs:
			value = str(value)
			group = [(key, value)]
			quoted = quote(value)
			if quoted != value: group.append((key, quoted))
			groups.append(group)
		return groups

	def _param_in(self, blob, key, value):
		needle = '%s=%s' % (key, value)
		start = 0
		while True:
			index = blob.find(needle, start)
			if index < 0: return False
			end = index + len(needle)
			if end >= len(blob) or blob[end] == '&': return True
			start = index + 1

	def _needles_in(self, groups, blob):
		return all(any(self._param_in(blob, key, value) for key, value in group) for group in groups)

	def _push_folder(self, params, attempts=2):
		# Container.Update is dropped while the previous directory is still applying.
		# The plugin records the directory it just committed. That is the signal, not the
		# busy dialog closing. After a trailer, one busy dialog stays up behind Extras until
		# Extras itself closes, so waiting for it made a finished list look like a dead click.
		groups = self._folder_needle_groups(params)
		monitor = kodi_utils.kodi_monitor()
		for _attempt in range(attempts):
			before = kodi_utils.folder_path() or ''
			kodi_utils.clear_property('sinanju.folder_done')
			self.folder_runner(params)
			idle = 0
			for _tick in range(80):
				if monitor.waitForAbort(0.05): return False
				done = kodi_utils.get_property('sinanju.folder_done') or ''
				path = kodi_utils.folder_path() or ''
				signaled = self._needles_in(groups, done) or (path != before and self._needles_in(groups, path))
				if signaled:
					idle += 1
					# Short gap after the directory is committed so the next update is not dropped.
					if idle >= 4: return True
				else: idle = 0
		return False

	def _finish_extras_return(self, reopen, play_url):
		# Back from a list lands on a folder whose only job is to open Extras.
		# Leaving that Extras steps the container back to the list it was opened from.
		# Play clears this before the video starts, so Stop or the end does not open Extras.
		if kodi_utils.get_property('sinanju.extras_return_close') != '1': return
		path = kodi_utils.folder_path() or ''
		if 'mode=extras_return_choice' not in path:
			kodi_utils.clear_property('sinanju.extras_return_close')
			dialogs.hide_return_cover()
			return
		if self.selected or reopen or play_url or getattr(self, 'new_params', None): return
		kodi_utils.clear_property('sinanju.extras_return_close')
		kodi_utils.clear_property('sinanju.extras_return_button')
		monitor = kodi_utils.kodi_monitor()
		busy_visible = 'Window.IsVisible(busydialog) | Window.IsVisible(busydialognocancel)'
		for _count in range(20):
			if monitor.waitForAbort(0.05): break
			if not kodi_utils.get_visibility(busy_visible) and not kodi_utils.get_visibility('System.HasModalDialog'): break
		# Do not wait for that Back. The list under this folder needs Python, and this script still holds it.
		kodi_utils.clear_property('sinanju.extras_return_uncover')
		kodi_utils.execute_builtin('Action(Back)')
		kodi_utils.run_plugin({'mode': 'extras_return_uncover_choice'})

	def show_keywords(self):
		keyword_id = dialogs.keywords_choice({'media_type': self.media_type, 'meta': self.meta})
		if not keyword_id: return
		mode, action = ('build_movie_list', 'tmdb_movie_keyword_results') if self.media_type == 'movie' else ('build_tvshow_list', 'tmdb_tv_keyword_results')
		self._open_folder({'mode': mode, 'action': action, 'key_id': keyword_id})

	def play_nextep(self):
		if self.nextep_season == None: return kodi_utils.ok_dialog(text='No Episodes Available')
		self.close_all()
		self.selected = 'RunPlugin(%s)' % self.build_url({
			'mode': 'playback.%s' % self.playback_key, 'media_type': 'episode', 'tmdb_id': self.tmdb_id,
			'season': self.nextep_season, 'episode': self.nextep_episode, 'autoplay': 'true',
			self.playback_key: self.playback_key
		})
		self.close()

	def play_random_episode(self):
		self.close_all()
		function = dialogs.random_choice({'meta': self.meta, 'poster': self.poster, 'return_choice': 'true'})
		if not function: return
		exec('EpisodeTools(self.meta).%s()' % function)
		self.close()

	def show_director(self):
		try: director = self.meta_get('director', None)[0]
		except: return self.notification('No Director Information Available')
		if not director: return
		self.set_current_params(set_starting_position=False)
		# onClick clears control_id. Without this, Back from the director page has no button,
		# and a trailer watched just before leaves focus on Trailer.
		clicked = getattr(self, '_clicked_button', None)
		if clicked: self.current_params['starting_position'] = [clicked, 0]
		self.new_params = {'mode': 'person_data_dialog', 'key_id': director, 'is_external': self.is_external, 'stacked': 'true'}
		window_manager(self)

	def show_options(self):
		params = {'content': self.options_media_type, 'tmdb_id': str(self.tmdb_id), 'poster': self.poster, 'is_external': self.is_external, 'from_extras': 'true'}
		return dialogs.options_menu_choice(params, self.meta)

	def show_recommended(self):
		mode, action = ('build_movie_list', 'tmdb_movies_recommendations') if self.media_type == 'movie' else ('build_tvshow_list', 'tmdb_tv_recommendations')
		self._open_folder({'mode': mode, 'action': action, 'key_id': self.tmdb_id, 'name': 'Recommended based on %s' % self.title})

	def show_related(self):
		mode, action = ('build_movie_list', 'trakt_movies_related') if self.media_type == 'movie' else ('build_tvshow_list', 'trakt_tv_related')
		self._open_folder({'mode': mode, 'action': action, 'key_id': self.imdb_id, 'name': 'Related to %s' % self.title})

	def show_more_like_this(self):
		return self.show_network()
		self.close_all()
		mode = 'build_movie_list' if self.media_type == 'movie' else 'build_tvshow_list'
		self.selected = self.folder_runner({'mode': mode, 'action': 'imdb_more_like_this', 'key_id': self.imdb_id, 'name': 'More Like This based on %s' % self.title})
		self.close()

	def show_similar(self):
		mode = 'build_movie_list' if self.media_type == 'movie' else 'build_tvshow_list'
		self._open_folder({'mode': mode, 'action': 'ai_similar', 'key_id': '%s|%s' % (self.media_type, self.tmdb_id), 'name': 'Similar based on %s' % self.title})

	def show_reviews(self):
		if not self.all_reviews: return self.notification('No Reviews')
		return self.select_item(self.control_id, self.show_text_media(text=self.all_reviews, current_index=0))

	def show_comments(self):
		if not self.all_comments: return self.notification('No Comments')
		return self.select_item(self.control_id, self.show_text_media(text=self.all_comments, current_index=0))

	def show_trivia(self):
		if not self.all_trivia: return self.notification('No Trivia')
		return self.select_item(self.control_id, self.show_text_media(text=self.all_trivia, current_index=0))

	def show_blunders(self):
		if not self.all_blunders: return self.notification('No Blunders')
		return self.select_item(self.control_id, self.show_text_media(text=self.all_blunders, current_index=0))

	def show_year(self):
		if not self.year: return self.notification('Error getting Year')
		mode, action = ('build_movie_list', 'tmdb_movies_year') if self.media_type == 'movie' else ('build_tvshow_list', 'tmdb_tv_year')
		self._open_folder({'mode': mode, 'action': action, 'key_id': self.year, 'name': 'More from %s' % self.year})

	def show_genre(self):
		try:
			genre_list = ','.join([i['id'] for i in (movie_genres() if self.media_type == 'movie' else tvshow_genres()) if i['name'] in self.genre])
			if not genre_list: return self.notification('Error getting Genres')
		except: return self.notification('Error getting Genres')
		mode, action = ('build_movie_list', 'tmdb_movies_genres') if self.media_type == 'movie' else ('build_tvshow_list', 'tmdb_tv_genres')
		self._open_folder({'mode': mode, 'action': action, 'key_id': genre_list, 'name': 'More from %s' % ', '.join([i for i in self.genre])})

	def show_network(self):
		try:
			network = self.meta_get('studio')[0]
			if self.media_type == 'movie':
				network_id = next(i['id'] for i in tmdb_api.tmdb_company_id(network)['results'] if i['name'] == network)
			else: network_id = network_id_for_name(network)
			if not network_id: return self.notification('Error getting Network')
		except: return self.notification('Error getting Network')
		mode, action = ('build_movie_list', 'tmdb_movies_companies') if self.media_type == 'movie' else ('build_tvshow_list', 'tmdb_tv_networks')
		self._open_folder({'mode': mode, 'action': action, 'key_id': network_id, 'name': 'More from %s' % network})

	def show_in_trakt_lists(self):
		media_type = 'movies' if self.media_type == 'movie' else 'shows'
		self._open_folder({'mode': 'trakt.list.in_trakt_lists', 'media_type': media_type,
							'imdb_id': self.imdb_id, 'category_name': '%s In Trakt Lists' % self.title})

	def show_trakt_manager(self):
		return dialogs.trakt_manager_choice({'tmdb_id': self.tmdb_id, 'imdb_id': self.imdb_id, 'tvdb_id': self.meta_get('tvdb_id', 'None'),
											'media_type': self.media_type, 'icon': self.poster})

	def show_simkl_manager(self):
		return dialogs.simkl_manager_choice({'tmdb_id': self.tmdb_id, 'imdb_id': self.imdb_id, 'tvdb_id': self.meta_get('tvdb_id', 'None'),
											'media_type': self.media_type, 'title': self.title, 'icon': self.poster})

	def show_mdblist_manager(self):
		return dialogs.mdblist_manager_choice({'tmdb_id': self.tmdb_id, 'imdb_id': self.imdb_id, 'tvdb_id': self.meta_get('tvdb_id', 'None'),
											'media_type': self.media_type, 'title': self.title, 'icon': self.poster})

	def show_punchplay_manager(self):
		return dialogs.punchplay_manager_choice({'tmdb_id': self.tmdb_id, 'imdb_id': self.imdb_id, 'tvdb_id': self.meta_get('tvdb_id', 'None'),
											'media_type': self.media_type, 'title': self.title, 'icon': self.poster})

	def show_personallists_manager(self):
		return dialogs.personallists_manager_choice({'list_type': self.media_type, 'tmdb_id': self.tmdb_id, 'title': self.title,
											'premiered': self.meta_get('premiered'), 'current_time': get_current_timestamp(), 'icon': self.poster})

	def show_tmdb_manager(self):
		return dialogs.tmdblists_manager_choice({'media_type': 'movie' if self.media_type == 'movie' else 'tv', 'tmdb_id': self.tmdb_id, 'icon': self.poster})

	def show_favorites_manager(self):
		return dialogs.favorites_manager_choice({'media_type': self.media_type, 'tmdb_id': str(self.tmdb_id), 'title': self.title, 'refresh': 'false'})

	def playback_choice(self):
		self.close_all()
		params = {'mode': 'playback_choice', 'media_type': self.media_type, 'meta': self.tmdb_id}
		self.selected = 'RunPlugin(%s)' % self.build_url(params)
		self.close()

	def _button_setting_number(self, control_id):
		return 12 if control_id == 112 else control_id

	def _is_button(self, control_id):
		try: control_id = int(control_id)
		except: return False
		return control_id in self.button_ids or control_id == 12

	def _focus_button(self, control_id):
		try: control_id = int(control_id)
		except: return False
		if control_id == 12: control_id = 112
		if control_id not in self.button_ids: return False
		try:
			self.setFocusId(control_id)
			return True
		except: return False

	def assign_buttons(self):
		setting_id_base = 'sinanju.extras.%s.button' % self.media_type
		for item in self.button_ids[:-1]:
			setting_id = setting_id_base + str(self._button_setting_number(item))
			try:
				button_action = self.get_setting(setting_id)
				button_label = self.button_label_values[self.media_type][button_action]
			except:
				self.restore_setting_default({'setting_id': setting_id.replace('sinanju.', ''), 'silent': 'true'})
				button_action = self.get_setting(setting_id)
				button_label = self.button_label_values[self.media_type][button_action]
			self.setProperty('button%s.label' % self._button_setting_number(item), button_label)
			self.button_action_dict[item] = button_action
		self.button_action_dict[2050] = 'show_plot'

	def _apply_button_labels(self):
		# The skin label is a fixed space. setLabel replaces it once the control exists.
		# An infolabel was redrawn as "0 Objects", and writing it again from a thread made Keywords flash.
		for item in self.button_ids[:-1]:
			action = self.button_action_dict.get(item)
			try: label = self.button_label_values[self.media_type][action]
			except: continue
			try: self.getControl(item).setLabel(label)
			except: pass

	def set_default_focus(self):
		try: self.setFocusId(10)
		except:
			self.close_all()
			self.close()

	def set_returning_focus(self, list_id, focus, sleep_time=700):
		try:
			self.sleep(sleep_time)
			self.setFocusId(list_id)
			if list_id not in self.button_ids: self.select_item(list_id, focus)
		except: self.set_default_focus()

	def set_current_params(self, set_starting_position=True):
		self.current_params = {'mode': 'extras_menu_choice', 'tmdb_id': self.tmdb_id, 'media_type': self.media_type, 'is_external': self.is_external}
		if getattr(self, 'anthology_season', None) not in (None, ''):
			self.current_params['simkl_anthology'] = 'true'
			self.current_params['season'] = self.anthology_season
			if str(self.meta_get('extras_match_list') or '') == 'true': self.current_params['anthology_list'] = 'true'
		if set_starting_position: self.current_params['starting_position'] = [self.control_id, self.get_position(self.control_id)]

	def set_starting_constants(self, kwargs):
		self.meta = kwargs.get('meta')
		self.meta_get = self.meta.get
		self.media_type, self.options_media_type = self.meta_get('mediatype'), kwargs.get('options_media_type')
		self.starting_position = kwargs.get('starting_position', None)
		self.is_external = kwargs.get('is_external').lower()
		self.item_action_dict, self.button_action_dict = {}, {}
		self.selected = None
		self.current_date = get_datetime()
		self.playback_key = settings.playback_key()
		self.current_params, self.new_params = {}, {}
		self.extra_info = self.meta_get('extra_info')
		self.extra_info_get = self.extra_info.get
		self.tmdb_id, self.imdb_id = self.meta_get('tmdb_id'), self.meta_get('imdb_id')
		self.folder_runner = kodi_utils.activate_window if self.is_external == 'true' else kodi_utils.container_update
		self.enabled_lists, self.enable_scrollbars = settings.extras_enabled(), settings.extras_enable_scrollbars()
		self.tmdb_api_key, self.omdb_api, self.mpaa_region = settings.tmdb_api_key(), settings.omdb_api_key(), settings.mpaa_region()
		self.display_extra_ratings = self.imdb_id and self.omdb_api not in ('empty_setting', '') and settings.extras_enable_extra_ratings()
		self.title, self.year, self.rootname = self.meta_get('title'), str(self.meta_get('year')), self.meta_get('rootname')
		rpdb_info = settings.rpdb_info('extras')
		self.rpdb_api_key, self.rpdb_format = rpdb_info['rpdb_api_key'], rpdb_info['rpdb_format']
		self.anthology_season = self.meta_get('extras_anthology_season') or ''
		self.poster = self.meta_get('poster') or self.empty_poster
		self.fanart = self.meta_get('fanart') or self.addon_fanart
		self.clearlogo = self.meta_get('clearlogo') or ''
		self.landscape = self.meta_get('landscape') or self.meta_get('fanart') or ''
		self.rating = str(round(self.meta_get('rating'), 1)) if self.meta_get('rating') not in ('', '%', 0, 0.0, None) else None
		self.mpaa, self.genre, self.network = self.meta_get('mpaa'), self.meta_get('genre'), self.meta_get('studio') or ''
		self.original_language = iso639_1_to_display_code(self.meta_get('original_language', '') or '')
		self.status, self.duration_data = self.extra_info_get('status', '').replace(' Series', ''), int(float(self.meta_get('duration'))/60)
		self.status_infoline_value = self.make_status_infoline()
		self.stinger_dialog = self.make_stinger_dialog()
		self.single_rating_data = {'rating': self.rating, 'icon': 'tmdb.png'}
		self.make_plot_and_tagline()

	def _retain_extras_theme(self):
		try: count = int(self.get_home_property('extras_open_count') or '0')
		except: count = 0
		self.set_home_property('extras_open_count', str(count + 1))
		if not self.get_home_property('window_theme.extras'):
			self.set_home_property('window_theme.extras', self.get_home_property('window_theme'))

	def _release_extras_theme(self):
		try: count = int(self.get_home_property('extras_open_count') or '1')
		except: count = 1
		count = max(0, count - 1)
		if count:
			self.set_home_property('extras_open_count', str(count))
			return
		self.clear_home_property('extras_open_count')
		self.clear_home_property('window_theme.extras')
		self.clear_home_property('window_theme.highlight.extras')

	def set_properties(self):
		self.assign_buttons()
		self.set_home_property('window_theme.extras', self.get_home_property('window_theme'))
		self.setProperty('media_type', self.media_type), self.setProperty('title', self.title), self.setProperty('year', self.year), self.setProperty('plot', self.plot)
		self.setProperty('genre', ', '.join(self.genre)), self.setProperty('network', ', '.join(self.network)), self.setProperty('enable_scrollbars', self.enable_scrollbars)
		self.setProperty('display_extra_ratings', 'true' if self.display_extra_ratings else 'false')

	def make_status_infoline(self):
		status_str = self.status
		if self.media_type == 'tvshow' and self.status == 'Returning':
			try: next_aired_date = self.extra_info_get('next_episode_to_air')['air_date']
			except: next_aired_date = None
			if next_aired_date: status_str = '%s %s' % (self.status, adjust_premiered_date(next_aired_date, settings.date_offset())[0].strftime('%d %B %Y'))
		return status_str

	def make_stinger_dialog(self):
		stinger_dialog = ''
		if self.media_type == 'movie':
			stinger_keys = self.meta_get('stinger_keys', None)
			if not stinger_keys:
				try:
					keywords = self.meta_get('keywords', [])
					stinger_keys = [i['name'] for i in keywords['keywords'] if i['name'] in ('duringcreditsstinger', 'aftercreditsstinger')]
				except: pass
			if stinger_keys:
				stinger_names = tuple(sorted([{'duringcreditsstinger': 'During', 'aftercreditsstinger': 'After'}[i] for i in stinger_keys], reverse=True))
				stinger_dialog = {1: '%s Credits Stinger', 2: '%s & %s Credits Stinger'}[len(stinger_names)] % stinger_names
		return stinger_dialog

	def set_infoline1(self, rating_data=None, remove_rating=False):
		if remove_rating:
			rating = None
			self.set_image(203, '')
		else:
			data = rating_data or self.single_rating_data
			rating, image = data['rating'], 'sinanju_flags/ratings/%s' % data['icon']
			if rating: self.set_image(203, image)
		self.set_label(2001, '[B]  •  [/B]'.join([i for i in (rating, self.year, self.original_language, self.mpaa, self.get_duration(), self.stinger_dialog, self.status_infoline_value) if i]))

	def set_infoline2(self):
		if self.media_type == 'movie':
			percent_watched = watched_status.get_progress_status_movie(watched_status.get_bookmarks_movie(), str(self.tmdb_id))
			if not percent_watched:
				try: percent_watched = '100' if watched_status.get_watched_status_movie(watched_status.watched_info_movie(), str(self.tmdb_id)) == 1 else '0'
				except: percent_watched = '0'
				if not percent_watched: percent_watched = 0
			line2 = '[B]  •  [/B]'.join([self.get_progress(percent_watched), self.get_finish(percent_watched)])
		else:
			line2 = '[B]  •  [/B]'.join([i for i in (self.get_next_episode(), self.get_last_aired(), self.get_next_aired()) if i])
		self.set_label(3001, line2)

	def close_all(self):
		kodi_utils.clear_property('sinanju.window_stack')
		kodi_utils.close_all_dialog()

class ShowTextMedia(BaseDialog):
	def __init__(self, *args, **kwargs):
		BaseDialog.__init__(self, *args)
		self.text = kwargs.get('text')
		self.position = kwargs.get('current_index', None)
		self.text_is_list = isinstance(self.text, list)
		self.len_text = len(self.text) if self.text_is_list else None
		self.window_id = 2099
		self.setProperty('poster', kwargs.get('poster'))

	def run(self):
		self.doModal()
		return self.position

	def onInit(self):
		self.update_text()
		self.setFocusId(self.window_id)	

	def onAction(self, action):
		if action in self.closing_actions: return self.close()
		if self.text_is_list:
			if action == self.left_action: return self.update_text('previous')
			if action == self.right_action: return self.update_text('next')

	def update_text(self, direction=None):
		if direction == 'previous': self.position = self.position - 1 if self.position > 0 else self.len_text - 1
		elif direction == 'next': self.position = 0 if self.position == self.len_text - 1 else self.position + 1
		self.set_text(2001, self.text[self.position] if self.text_is_list else self.text)
		if self.text_is_list:
			if self.position == 0: self.setProperty('previous_display', 'false')
			else: self.setProperty('previous_display', 'true')
			if self.position == self.len_text - 1: self.setProperty('next_display', 'false')
			else: self.setProperty('next_display', 'true')
		else: self.setProperty('previous_display', 'false'), self.setProperty('next_display', 'false')
