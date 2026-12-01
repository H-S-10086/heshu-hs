# -*- coding: utf-8 -*-
"""蓝牙应急通道的纯逻辑测试（不触碰真实蓝牙无线电）"""

import unittest
import uuid

import bt_link


class SdpRecordTest(unittest.TestCase):
    def test_record_is_sequence_and_matches_length(self):
        record = bt_link.build_sdp_record(7, "测试")
        self.assertEqual(record[0], 0x35)
        self.assertEqual(record[1], len(record) - 2)

    def test_rfcomm_channel_is_encoded(self):
        record = bt_link.build_sdp_record(19)
        # ProtocolDescriptorList 里的 [RFCOMM UUID16=0x0003, uint8 channel]
        self.assertIn(bytes([0x00, 0x03, 0x08, 19]), record)

    def test_custom_uuid_is_in_service_class_list(self):
        record = bt_link.build_sdp_record(3)
        self.assertIn(uuid.UUID(bt_link.SERVICE_UUID).bytes, record)

    def test_bt_addr_little_endian_format(self):
        self.assertEqual(bt_link.format_bt_addr(0x112233445566),
                         "11:22:33:44:55:66")

    def test_guid_conversion(self):
        guid = bt_link.guid_from_uuid(bt_link.SERVICE_UUID)
        self.assertEqual(guid.Data1, 0x7D8F3A2E)
        self.assertEqual(guid.Data2, 0x6B1C)
        self.assertEqual(guid.Data3, 0x4F5A)


if __name__ == "__main__":
    unittest.main()
