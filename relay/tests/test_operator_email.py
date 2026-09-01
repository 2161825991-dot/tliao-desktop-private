from app.code_store import OperatorEmailProvider


class FakePipeline:
    def __init__(self, redis):
        self.redis = redis
        self.operations = []

    def get(self, key):
        self.operations.append(("get", key))
        return self

    def delete(self, key):
        self.operations.append(("delete", key))
        return self

    def execute(self):
        output = []
        for operation, key in self.operations:
            if operation == "get":
                output.append(self.redis.values.get(key))
            else:
                output.append(1 if self.redis.values.pop(key, None) else 0)
        return output


class FakeRedis:
    def __init__(self):
        self.values = {}
        self.ttls = {}

    def setex(self, key, ttl, value):
        self.values[key] = value
        self.ttls[key] = ttl

    def pipeline(self, transaction=True):
        assert transaction is True
        return FakePipeline(self)


def test_operator_code_is_short_lived_and_can_be_retrieved_only_once(caplog):
    redis = FakeRedis()
    provider = OperatorEmailProvider(redis, 600)
    provider.deliver("owner@tliao.internal", "123456")

    key = provider.key("owner@tliao.internal")
    assert redis.ttls[key] == 600
    assert "123456" not in caplog.text
    assert provider.take("owner@tliao.internal") == "123456"
    assert provider.take("owner@tliao.internal") is None
