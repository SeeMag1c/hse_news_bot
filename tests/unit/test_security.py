import pytest

from app.utils.security import UnsafeURLError, is_public_ip, validate_public_url


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.1", "169.254.169.254", "::1"])
def test_private_addresses_are_not_public(address):
    assert not is_public_ip(address)


@pytest.mark.asyncio
async def test_private_url_is_blocked():
    with pytest.raises(UnsafeURLError):
        await validate_public_url("http://127.0.0.1/admin")

