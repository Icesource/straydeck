"""Bounded inbox work on serve's existing resource refresh loop."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import shutil
import threading
from _resource_inbox import Inbox, discover
from _resource_watch_provider import observe


class Monitor:
    def __init__(self, store, cache_dir, run, summarize):
        self.stopped = threading.Event()
        self.tick_lock = threading.Lock()
        self.inbox = Inbox(store)
        self.cache_dir = cache_dir
        self.run = run
        self.summarize = summarize
        self.pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix='mr-observe')
        self.ai_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='inbox-explain')
        self.ai_future = None
        # Interrupted explanations are presentation failures, not lost messages.
        with store.transaction() as con:
            con.execute("UPDATE resource_inbox SET ai_state='failed' WHERE ai_state='running'")
        # Publish known associations before HTTP becomes ready. Platform reads
        # remain asynchronous; opening the UI must not race a 30-second timer.
        try:
            dashboard = json.loads((Path(cache_dir) / 'dashboard.json').read_text())
        except (OSError, ValueError):
            dashboard = {}
        self.inbox.register(discover(store, cache_dir, dashboard))

    def tick(self, dashboard, foreground_ids=()):
        with self.tick_lock:
            if not self.stopped.is_set():
                self._tick(dashboard, foreground_ids)

    def _tick(self, dashboard, foreground_ids=()):
        self.inbox.register(discover(self.inbox.store, self.cache_dir, dashboard))
        targets = self.inbox.due(foreground_ids=foreground_ids)
        available = bool(shutil.which('a1'))
        def fetch(target):
            if not available:
                return None, '未找到 a1 CLI，请安装后重试'
            try:
                return observe(target['artifact'], self.run, target['previous']), ''
            except Exception as error:
                return None, str(error)
        futures = {self.pool.submit(fetch,target):target for target in targets}
        for future in as_completed(futures):
            target = futures[future]
            observation, error = future.result()
            if self.stopped.is_set():
                return
            # Use the UI only to accelerate a read, never to decide enrollment.
            interval = 30 if target['artifact']['identity'] in foreground_ids else 180
            self.inbox.record(target,observation,error,interval=interval)
        if self.summarize and (self.ai_future is None or self.ai_future.done()):
            self.ai_future = self.ai_pool.submit(self.inbox.summarize_one,self.summarize)

    def close(self):
        self.stopped.set()
        # Drain before serve relinquishes its cache lease; no late writer from
        # a retired owner can update the next generation's observations.
        with self.tick_lock:
            self.pool.shutdown(wait=True,cancel_futures=True)
            self.ai_pool.shutdown(wait=True,cancel_futures=True)
