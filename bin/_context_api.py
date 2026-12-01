"""One context command adapter for browser and CLI."""
import os
from _context_library import Library, ContextError
from _context_publish import publish, _LOCK


class ContextAPI:
    def _handle_context(self, body):
        try:
            if not isinstance(body, dict):
                raise ContextError('需要 JSON 对象')
            library = Library(self._context_store(), home=os.environ.get('STRAY_CONTEXT_HOME'))
            action = body.get('action')
            if action == 'draft':
                from _context_draft import draft
                result = draft(library, text=body.get('text', ''), source_path=body.get('source_path', ''))
            elif action == 'list':
                result = library.view(query=body.get('query', ''), tags=body.get('tags'),
                                      session=body.get('session', ''), project=body.get('project', ''),
                                      applicable=body.get('applicable') is True)
            elif action == 'read':
                result = library.read(body.get('id'), outline=body.get('outline') is True,
                                      section=body.get('section', ''), session=body.get('session', ''),
                                      record=body.get('record') is True)
            elif action == 'put':
                with _LOCK:
                    result = library.put(body.get('rule'), body.get('operation_id'))
                    result['publication'] = publish(library)
            elif action == 'publish':
                result = publish(library)
            elif action == 'choose':
                result = library.choose(body.get('session'), body.get('id'), body.get('choice'))
            elif action == 'history':
                result = library.history(body.get('id'))
            elif action == 'open-source':
                result = library.open_source(body.get('id'))
            elif action == 'sources':
                result = {'items': library.sources()}
            else:
                raise ContextError('未知上下文命令')
            return self._reply(200, result)
        except ContextError as error:
            return self._reply(error.status, {'error': str(error)})
        except (ValueError, TypeError, OSError) as error:
            return self._reply(400, {'error': str(error)})
        except Exception:
            return self._reply(503, {'error': '上下文库暂不可用，请重试；服务升级后需要重启'})
