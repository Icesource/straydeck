"""Read/acknowledge resource messages without affecting Agent attention."""
from urllib.parse import parse_qs, urlparse


class ResourceInboxAPI:
    def _handle_resource_inbox_feed(self):
        try:
            return self._reply(200, self._resource_inbox_service().feed())
        except Exception:
            return self._reply(503, {'error':'动态暂不可用，请重试'})

    def _handle_resource_inbox(self):
        try:
            q = parse_qs(urlparse(self.path).query)
            before = int(q['before'][0]) if q.get('before') else None
            return self._reply(200, self._resource_inbox_service().view(
                before=before, unread=q.get('unread') == ['1']))
        except ValueError as error:
            return self._reply(400, {'error':str(error)})
        except Exception:
            return self._reply(503, {'error':'收件箱暂不可用，请重试'})

    def _handle_resource_inbox_read(self, body):
        try:
            return self._reply(200, self._resource_inbox_service().mark_read(body.get('ids'), through_id=body.get('through_id')))
        except ValueError as error:
            return self._reply(400, {'error':str(error)})
        except Exception:
            return self._reply(503, {'error':'消息已读状态保存失败，请重试'})

    def _handle_resource_inbox_track(self, body):
        try:
            associations = self._resource_inbox_candidates(str(body.get('card') or ''))
            url = str(body.get('url') or '')
            selected = [(cid, artifact) for cid, artifact in associations if artifact.get('url') == url]
            from _resource_inbox import artifact_key
            if not selected or not artifact_key(selected[0][1]):
                return self._reply(400, {'error':'只能跟踪这张卡已关联的 MR'})
            if not self._resource_inbox_service().register(selected):
                return self._reply(409, {'error':'卡片已归档或删除，未加入跟踪'})
            return self._reply(200, {'ok':True})
        except KeyError:
            return self._reply(404, {'error':'卡片不存在'})
        except Exception:
            return self._reply(503, {'error':'添加跟踪失败，请重试'})
