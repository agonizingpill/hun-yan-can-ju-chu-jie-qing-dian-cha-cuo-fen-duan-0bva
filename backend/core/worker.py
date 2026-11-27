import json
from pathlib import Path
from threading import Thread
from traceback import print_exc

from core.queueing import QUEUE, broker, pop_review, requeue_processing_reviews
from domain.learning import calculate
from domain import review

pulse = Path('/tmp/compute-heartbeat')


def serve_compute():
    while True:
        broker.ping()
        pulse.touch()
        item = broker.blmove(QUEUE, f'{QUEUE}:processing', timeout=2, src='LEFT', dest='RIGHT')
        if item is None:
            continue
        job = json.loads(item)
        status = {'owner': job['owner'], 'input': job['input']}
        try:
            status.update(status='ready', result=calculate(job['input']))
        except ValueError as exc:
            status.update(status='rejected', detail=str(exc))
        except Exception:
            print_exc()
            status.update(status='rejected', detail='计算失败，请检查输入和 worker 日志')
        with broker.pipeline() as pipe:
            pipe.set(f'compute:{job["token"]}', json.dumps(status, allow_nan=False), ex=86400)
            pipe.lrem(f'{QUEUE}:processing', 1, item)
            pipe.execute()
        pulse.touch()


def serve_reviews():
    while True:
        broker.ping()
        pulse.touch()
        code = pop_review(timeout=2)
        if code is None:
            continue
        try:
            review.serve_once(code)
        except Exception:
            print_exc()
        pulse.touch()


def serve():
    Thread(target=serve_reviews, name='review-worker', daemon=True).start()
    serve_compute()


if __name__ == '__main__':
    for raw in broker.lrange(f'{QUEUE}:processing', 0, -1):
        with broker.pipeline() as pipe:
            pipe.lpush(QUEUE, raw)
            pipe.lrem(f'{QUEUE}:processing', 1, raw)
            pipe.execute()
    requeue_processing_reviews()
    serve()
