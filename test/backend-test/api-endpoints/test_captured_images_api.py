# Copyright 2025 Amazon Web Services, Inc.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

from html import unescape
from local_server_base_test_case import LocalServerBaseTestCase
from unittest.mock import patch, call
from fastapi.testclient import TestClient
import base64
import json
import os
import shutil
import tempfile


import logging

logger = logging.getLogger(__name__)

class TestCapturedImages(LocalServerBaseTestCase):
    def setUp(self):
        super().setUp()

        from app import app
        from endpoints.image_source import Query
        self.client = TestClient(app)
        app.dependency_overrides[Query] = self.override_query_parameter_validation

    def tearDown(self):
        super().tearDown()

    # Override query parameter for unit test purpose,
    # because test files all store in "test/backend-test/..."
    def override_query_parameter_validation(q: str):
        return q

    @patch("os.path.exists", return_value=True)
    @patch("utils.captured_images_utils.get_images", return_value={"root": []})
    def test_list_captured_images(self, get_images_mock, mock_path_exists):
        response = self.client.get("/captured-images?path=/aws_dda/image-capture/fake")
        get_images_mock.assert_called_once()
        assert get_images_mock.mock_calls == [call('/aws_dda/image-capture/fake', 12)]
        assert response.status_code == 200, f"status_code: {response.status_code}"

    def test_list_captured_images_invalid_path(self):
        response = self.client.get("/captured-images")
        assert response.status_code == 400, f"status_code: {response.status_code}"
        assert "{'type': 'missing', 'loc': ('query', 'path'), 'msg': 'Field required'}" in  response.json()['message']

    def test_list_captured_images_non_exist_path(self):
        response = self.client.get("/captured-images?path=/aws_dda/image-capture/nonexist")
        assert response.status_code == 404, f"status_code: {response.status_code}"
        assert "The server can't get captured Images. Error: 'No images were found in /aws_dda/image-capture/nonexist'." in response.json()['message']

    @patch("os.path.exists", return_value=True)
    @patch("utils.captured_images_utils.get_images", return_value={"root": []})
    def test_list_captured_images_outside_capture_dir(self, get_images_mock, mock_path_exists):
        response = self.client.get("/captured-images?path=/aws_dda/image-capture/fake/../../inference-results")
        get_images_mock.assert_not_called()
        assert response.status_code == 404, f"status_code: {response.status_code}"
        assert "The server can't get captured Images. Error: 'No images were found in /aws_dda/image-capture/fake/../../inference-results'." in response.json()['message']

    @patch("os.path.isfile", return_value=True)
    @patch("utils.captured_images_utils.delete_image", return_value="")
    def test_delete_captured_images(self, get_images_mock, mock_file_exists):
        response = self.client.delete("/captured-images?filePath=/aws_dda/image-capture/test-fake.jpg")
        get_images_mock.assert_called_once()
        assert call('/aws_dda/image-capture/test-fake.jpg') in get_images_mock.mock_calls
        assert response.status_code == 200, f"status_code: {response.status_code}"

    @patch("os.path.isfile", return_value=False)
    @patch("utils.captured_images_utils.delete_image", return_value="")
    def test_delete_captured_images_non_exists_file(self, get_images_mock, mock_file_nonexists):
        response = self.client.delete("/captured-images?filePath=/aws_dda/image-capture/test-fake-non.jpg")
        assert response.status_code == 404, f"status_code: {response.status_code}"
        assert "The server can't delete the captured images. Error: 'No images were found in /aws_dda/image-capture/test-fake-non.jpg'." in response.json()['message']

    @patch("os.path.isfile", return_value=True)
    @patch("utils.captured_images_utils.delete_image", return_value="")
    def test_delete_captured_images_outside_capture_dir(self, delete_image_mock, mock_file_exists):
        response = self.client.delete("/captured-images?filePath=/aws_dda/image-capture/fake/../../inference-results/test-fake.jpg")
        delete_image_mock.assert_not_called()
        assert response.status_code == 404, f"status_code: {response.status_code}"
        assert "The server can't delete the captured images. Error: 'No images were found in /aws_dda/image-capture/fake/../../inference-results/test-fake.jpg'." in response.json()['message']

    def test_delete_captured_images_invalid_path(self):
        response = self.client.delete("/captured-images")
        logger.info(response.json())
        assert response.status_code == 400, f"status_code: {response.status_code}"
        assert "{'type': 'missing', 'loc': ('query', 'filePath'), 'msg': 'Field required'}" in  response.json()['message']


class TestCapturedImagesInCaptureDir(LocalServerBaseTestCase):
    """Both routes over real files. They act on a path that resolves to a
    place below the image capture directory, and answer any other path as
    they answer one that does not exist.

    The image capture directory is a temporary one. Beside it is a directory
    that is not part of it, although its name begins with the same letters.
    """

    def setUp(self):
        super().setUp()
        from utils import captured_images_utils

        # The tree has the form that the routes' patterns ask for:
        # .../aws_dda/image-capture/<name>.
        top = os.path.realpath(tempfile.mkdtemp(prefix="captured-images-"))
        self.addCleanup(shutil.rmtree, top)
        self.capture_dir = os.path.join(top, "aws_dda", "image-capture")
        self.source_dir = os.path.join(self.capture_dir, "source1")
        self.other_dir = os.path.join(top, "aws_dda", "image-capture-other")
        os.makedirs(self.source_dir)
        os.makedirs(self.other_dir)
        self.captured_image = self._write(self.source_dir, "capture-1.jpg", b"captured")
        self.other_image = self._write(self.other_dir, "other-1.jpg", b"other")
        self._start(patch("utils.constants.IMAGE_CAPTURE_DIR", self.capture_dir))

        # conftest.py puts BaseModel in the place of pydantic.RootModel, so
        # the response model of GET has a field "root" in these tests. The
        # files are read by the real get_images.
        get_images = captured_images_utils.get_images
        self.get_images = self._start(patch(
            "utils.captured_images_utils.get_images",
            side_effect=lambda path, max_images: {"root": get_images(path, max_images)}))

    def _start(self, patcher):
        started = patcher.start()
        self.addCleanup(patcher.stop)
        return started

    @staticmethod
    def _write(directory, name, content):
        path = os.path.join(directory, name)
        with open(path, "wb") as image:
            image.write(content)
        return path

    def _link_to_other_dir(self):
        link = os.path.join(self.source_dir, "link")
        os.symlink(self.other_dir, link)
        return link

    def _list(self, path):
        return self.client.get("/captured-images", params={"path": path})

    def _delete(self, file_path):
        return self.client.delete("/captured-images", params={"filePath": file_path})

    def _assert_not_listed(self, response):
        assert response.status_code == 404, f"status_code: {response.status_code}, body: {response.text}"
        assert "No images were found in" in response.json()['message']
        self.get_images.assert_not_called()

    def _assert_not_deleted(self, response, file_path):
        assert os.path.isfile(file_path), f"{file_path} is gone"
        assert response.status_code == 404, f"status_code: {response.status_code}, body: {response.text}"
        assert "No images were found in" in response.json()['message']

    def test_list_images_of_a_directory_in_the_capture_dir(self):
        response = self._list(self.source_dir)
        assert response.status_code == 200, f"status_code: {response.status_code}, body: {response.text}"
        assert response.json() == {"root": [
            {"path": self.captured_image, "image": base64.b64encode(b"captured").decode()},
        ]}

    def test_list_finds_nothing_at_a_path_that_resolves_outside_the_capture_dir(self):
        response = self._list(os.path.join(self.source_dir, "..", "..", "image-capture-other"))
        self._assert_not_listed(response)

    def test_list_finds_nothing_behind_a_link_that_leads_outside_the_capture_dir(self):
        response = self._list(self._link_to_other_dir())
        self._assert_not_listed(response)

    def test_list_finds_nothing_at_the_capture_dir_itself(self):
        response = self._list(os.path.join(self.source_dir, ".."))
        self._assert_not_listed(response)

    def test_list_finds_nothing_at_a_path_with_a_nul_character(self):
        response = self._list(self.source_dir + "\x00")
        self._assert_not_listed(response)

    def test_delete_an_image_in_the_capture_dir(self):
        response = self._delete(self.captured_image)
        assert response.status_code == 200, f"status_code: {response.status_code}, body: {response.text}"
        assert response.json() == "capture-1.jpg"
        assert not os.path.exists(self.captured_image)

    def test_delete_keeps_a_file_at_a_path_that_resolves_outside_the_capture_dir(self):
        response = self._delete(
            os.path.join(self.source_dir, "..", "..", "image-capture-other", "other-1.jpg"))
        self._assert_not_deleted(response, self.other_image)

    def test_delete_keeps_a_file_behind_a_link_that_leads_outside_the_capture_dir(self):
        response = self._delete(os.path.join(self._link_to_other_dir(), "other-1.jpg"))
        self._assert_not_deleted(response, self.other_image)

    def test_delete_finds_nothing_at_a_path_with_a_nul_character(self):
        response = self._delete(self.captured_image + "\x00")
        self._assert_not_deleted(response, self.captured_image)
