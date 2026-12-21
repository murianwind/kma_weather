"""conftest의 frame_helper_for_fake_hass 가 실제 hass 테스트에 끼어들지 않는지 확인한다.

가짜 hass 테스트 뒤에 실제 hass 테스트가 와도, 실제 테스트에서는 실제 hass가 frame 도우미를 쓴다.
"""
from homeassistant.helpers import frame


def test_fake_hass_test_gets_a_ready_frame_helper():
    # Given 실제 hass fixture를 쓰지 않는 테스트에서도 Then frame 도우미가 준비돼 있다
    assert frame._hass.hass is not None


async def test_real_hass_test_uses_real_hass_for_frame_helper(hass):
    # Given 앞 테스트가 가짜로 준비했다가 되돌린 뒤 실제 hass 테스트가 오면
    # Then frame 도우미는 그 실제 hass를 쓴다
    assert frame._hass.hass is hass


def test_fake_hass_is_prepared_again_after_real_hass_test():
    # Given 실제 hass 테스트가 끝난 뒤에도 Then 다음 가짜 hass 테스트에서 다시 준비돼 있다
    assert frame._hass.hass is not None
