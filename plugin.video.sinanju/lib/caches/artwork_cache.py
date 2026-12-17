# -*- coding: utf-8 -*-
import os
import sqlite3
from caches.base_cache import open_db, ensure_database_tables, database_locations
# from modules.kodi_utils import logger

# User artwork overrides live in their own database (artwork.db), not in metacache.db, so
# clearing or rebuilding the metadata caches never removes a choice the user made.
# season / episode are -1 when they do not apply (movie, show) so the unique key never holds NULLs.

_COLUMNS = (('media_type', 'text'), ('tmdb_id', 'text'), ('season', 'integer'), ('episode', 'integer'), ('art_type', 'text'), ('url', 'text'))

class ArtworkCache:
	_ready = False

	def _connect(self):
		# Closed after each use so SQLite folds its write-ahead log into artwork.db.
		if not ArtworkCache._ready:
			ensure_database_tables('artwork_db')
			ArtworkCache._ready = True
		return open_db('artwork_db')

	def get_all_overrides(self):
		"""Every stored row as (media_type, tmdb_id, season, episode, art_type, url), unvalidated.
		None when the read failed, so a failure is never mistaken for an empty database."""
		try:
			with self._connect() as dbcon:
				return [tuple(i) for i in dbcon.execute('SELECT media_type, tmdb_id, season, episode, art_type, url FROM artwork_overrides').fetchall()]
		except: return None

	def set_override(self, media_type, tmdb_id, season, episode, art_type, url):
		try:
			with self._connect() as dbcon:
				dbcon.execute('INSERT OR REPLACE INTO artwork_overrides VALUES (?, ?, ?, ?, ?, ?)',
							(media_type, str(tmdb_id), int(season), int(episode), art_type, url))
			return True
		except: return False

	def delete_override(self, media_type, tmdb_id, season, episode, art_type):
		try:
			with self._connect() as dbcon:
				dbcon.execute('DELETE FROM artwork_overrides WHERE media_type=? AND tmdb_id=? AND season=? AND episode=? AND art_type=?',
							(media_type, str(tmdb_id), int(season), int(episode), art_type))
			return True
		except: return False

	def export_snapshot(self, dest_path):
		"""Write a consistent single-file copy of every committed row (including data still in the WAL) to dest_path.
		Uses the SQLite backup API, so open readers and writers on the live database do not matter."""
		with self._connect(): pass  # makes sure the table exists
		source = sqlite3.connect(database_locations('artwork_db'), timeout=20)
		try:
			target = sqlite3.connect(dest_path)
			try:
				source.backup(target)
				target.execute('PRAGMA journal_mode = DELETE')
				target.commit()
			finally: target.close()
		finally: source.close()

	def replace_all(self, rows):
		"""Replace every row with rows (already validated) in one transaction. The live database file is never deleted or swapped, so a
		failure part way rolls back and leaves the existing choices exactly as they were. True on success."""
		try:
			with self._connect(): pass  # makes sure the table exists
			dbcon = sqlite3.connect(database_locations('artwork_db'), timeout=20, isolation_level=None)
			try:
				dbcon.execute('BEGIN IMMEDIATE')
				try:
					dbcon.execute('DELETE FROM artwork_overrides')
					dbcon.executemany('INSERT OR REPLACE INTO artwork_overrides VALUES (?, ?, ?, ?, ?, ?)', rows)
					dbcon.execute('COMMIT')
				except BaseException:
					dbcon.execute('ROLLBACK')
					raise
			finally: dbcon.close()
			return True
		except Exception: return False

def read_backup(path):
	"""Rows of a backup copy of artwork.db. Raises ValueError unless the file is an intact SQLite database with the expected table."""
	try:
		if not os.path.isfile(path) or os.path.getsize(path) == 0: raise ValueError('empty or missing file')
		dbcon = sqlite3.connect(path)  # a staged temporary copy, safe to open normally even if it was saved in WAL mode
		try:
			if dbcon.execute('PRAGMA integrity_check').fetchall() != [('ok',)]: raise ValueError('failed the integrity check')
			info = [(i[1], (i[2] or '').lower()) for i in dbcon.execute('PRAGMA table_info(artwork_overrides)').fetchall()]
			if info != list(_COLUMNS): raise ValueError('unexpected table layout')
			return [tuple(i) for i in dbcon.execute('SELECT media_type, tmdb_id, season, episode, art_type, url FROM artwork_overrides').fetchall()]
		finally: dbcon.close()
	except sqlite3.Error as e: raise ValueError('not a usable artwork database (%s)' % e)

artwork_cache = ArtworkCache()
