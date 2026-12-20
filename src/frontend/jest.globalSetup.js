/*
 *
 * Copyright 2025 Amazon Web Services, Inc.
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 *  You may obtain a copy of the License at
 *
 *      http://www.apache.org/licenses/LICENSE-2.0
 *
 *  Unless required by applicable law or agreed to in writing, software
 *  distributed under the License is distributed on an "AS IS" BASIS,
 *  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 *
 */

// Jest runs this once, before the tests of a run: it is the "globalSetup" of
// the "jest" key in package.json. It checks "transformIgnorePatterns" of the
// same key. package.json cannot hold a comment, so what that pattern is for
// is said here.
//
// Jest hands a file to its transformer before it loads it, which is Babel for
// a script, unless the file's path matches one of those patterns. The pattern
// is the one that react-scripts sets by default for the scripts of packages,
// which leaves them as they are, with one exception: the scope
// @cloudscape-design. Its components are ES modules, which Jest 27 cannot
// load without a transform.
//
// A pattern that matches a file that has to be transformed fails the tests
// that load the file, and Jest says why. A pattern that matches no path
// fails no test: Jest then transforms every file of every package, the tests
// take longer, and nothing says so. So the check below fails the run instead.
const path = require("path");
const { transformIgnorePatterns } = require("./package.json").jest;

// Package files that Jest has to leave as they are: one of a package without
// a scope and one of a package with a scope. The second is a helper that
// Babel itself loads when it starts. While Jest transformed that helper, a
// Jest process that began a moment after another one on an empty Jest cache
// could not start its test file: "_interopRequireDefault is not a function".
const LEFT_AS_THEY_ARE = [
  path.join(__dirname, "node_modules", "react", "index.js"),
  path.join(
    __dirname,
    "node_modules",
    "@babel",
    "runtime",
    "helpers",
    "interopRequireDefault.js"
  ),
];

module.exports = () => {
  // Without patterns of its own, the application has those of react-scripts.
  if (transformIgnorePatterns === undefined) {
    return;
  }
  // As Jest decides it: no pattern, or one expression made of all of them.
  const ignored =
    transformIgnorePatterns.length > 0
      ? new RegExp(transformIgnorePatterns.join("|"))
      : undefined;
  const transformed = LEFT_AS_THEY_ARE.filter(
    (file) => !(ignored && ignored.test(file))
  );
  if (transformed.length > 0) {
    throw new Error(
      `"transformIgnorePatterns" in package.json does not match ` +
        `${transformed.join(" and ")}, so Jest would transform files of ` +
        `packages that need no transform. See ${__filename}.`
    );
  }
};
