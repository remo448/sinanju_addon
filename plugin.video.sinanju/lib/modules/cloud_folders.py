# -*- coding: utf-8 -*-
from urllib.parse import unquote


def is_video_filename(name, extensions):
	text = unquote(str(name or '')).replace('\\', '/')
	text = text.split('?', 1)[0].split('#', 1)[0].strip()
	leaf = text.rsplit('/', 1)[-1].lower()
	if not leaf:
		return False
	return leaf.endswith(tuple(extensions))


def normalize_path(path):
	text = unquote(str(path or '')).replace('\\', '/')
	text = text.split('?', 1)[0].split('#', 1)[0].strip()
	while text.startswith('./'):
		text = text[2:]
	return text.strip('/')


def leaf_name(path):
	text = normalize_path(path)
	if not text:
		return ''
	return text.rsplit('/', 1)[-1]


def join_path(parent, name):
	parent = normalize_path(parent)
	name = normalize_path(name)
	if parent and name:
		return '%s/%s' % (parent, name)
	return name or parent


def level(entries, folder_path=''):
	'''One folder level. A folder is listed only when a video sits under it.'''
	prefix = normalize_path(folder_path)
	folders = {}
	files = []
	for entry in entries or []:
		if not isinstance(entry, dict):
			continue
		rel = normalize_path(entry.get('rel_path') or '')
		if not rel:
			continue
		if prefix:
			if not rel.startswith(prefix + '/'):
				continue
			rest = rel[len(prefix) + 1:]
		else:
			rest = rel
		if not rest:
			continue
		if '/' not in rest:
			files.append(entry)
			continue
		folder_name = rest.split('/', 1)[0]
		if not folder_name:
			continue
		key = folder_name.lower()
		if key not in folders:
			folders[key] = folder_name
	folder_names = [folders[key] for key in sorted(folders)]
	files.sort(key=lambda entry: normalize_path(entry.get('rel_path') or '').lower())
	return folder_names, files
